"""验证派单权限、子进程默认拒绝及 macOS 内核访问边界。

作者：wangzhichao
创建日期：2026-12-08
"""

from copy import deepcopy
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import permissions


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        self.policy = {
            "project": "fixture",
            "repositories": ["repo-a", "repo-b"],
            "roles": {
                "Verifier": {
                    "agents": ["approved-agent"],
                    "task_types": ["test"],
                    "authorization_modes": ["read_only"],
                    "environments": ["local"],
                },
            },
        }
        self.spec = {
            "project": "fixture",
            "role": "Verifier",
            "task_type": "test",
            "authorization": {"mode": "read_only", "scope": ["repo-a test"]},
            "repositories": [{"repo_id": "repo-a"}],
        }

    def test_approves_exact_project_role_type_agent_environment_and_repository(self):
        permissions.assert_admission(self.policy, self.spec, "approved-agent", ["repo-a"])

    def test_blocks_unapproved_launch_parameters(self):
        for agent, repositories, environment in (
            ("other-agent", ["repo-a"], "local"),
            ("approved-agent", ["repo-b"], "local"),
            ("approved-agent", ["repo-a", "repo-a"], "local"),
            ("approved-agent", ["repo-a"], "other-host"),
        ):
            with self.subTest(agent=agent, repositories=repositories, environment=environment):
                with self.assertRaises(ValueError):
                    permissions.assert_admission(self.policy, self.spec, agent, repositories, environment=environment)

    def test_rejects_mismatched_project_and_repo_outside_policy(self):
        changed = deepcopy(self.spec)
        changed["project"] = "other"
        with self.assertRaisesRegex(ValueError, "项目"):
            permissions.assert_admission(self.policy, changed, "approved-agent", ["repo-a"])
        changed["project"] = "fixture"
        changed["repositories"][0]["repo_id"] = "repo-c"
        with self.assertRaisesRegex(ValueError, "白名单"):
            permissions.assert_admission(self.policy, changed, "approved-agent", ["repo-c"])

    def test_role_ceiling_blocks_write_or_executor_tasks_for_verifier(self):
        self.policy["roles"]["Verifier"]["authorization_modes"].append("authorized_write")
        self.spec["authorization"]["mode"] = "authorized_write"
        with self.assertRaisesRegex(ValueError, "授权模式"):
            permissions.assert_admission(self.policy, self.spec, "approved-agent", ["repo-a"])
        self.spec["authorization"]["mode"] = "read_only"
        self.policy["roles"]["Verifier"]["task_types"].append("merge")
        self.spec["task_type"] = "merge"
        with self.assertRaisesRegex(ValueError, "任务类型"):
            permissions.assert_admission(self.policy, self.spec, "approved-agent", ["repo-a"])


class IsolationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.checkout = self.root / "checkout"
        self.scratch = self.root / "scratch"
        self.checkout.mkdir()
        self.scratch.mkdir(mode=0o700)

    def test_no_platform_or_probe_fallback(self):
        with patch.object(permissions.sys, "platform", "linux"):
            with self.assertRaisesRegex(ValueError, "缺少 macOS Seatbelt"):
                permissions.contain_command(["/usr/bin/true"], self.checkout, self.scratch)
        if sys.platform != "darwin":
            return
        with patch.object(permissions.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 1, stderr=b"test rejection")):
            with self.assertRaisesRegex(ValueError, "test rejection"):
                permissions.contain_command(["/usr/bin/true"], self.checkout, self.scratch)

    @unittest.skipUnless(sys.platform == "darwin", "依赖 macOS Seatbelt")
    def test_rejects_shared_scratch_and_unsafe_writable_or_readable_paths(self):
        shared = self.root / "shared"
        shared.mkdir(mode=0o750)
        with self.assertRaisesRegex(ValueError, "仅当前用户"):
            permissions.contain_command(["/usr/bin/true"], self.checkout, shared)
        nested = self.checkout / "nested"
        nested.mkdir()
        with self.assertRaisesRegex(ValueError, "独立"):
            permissions.contain_command(["/usr/bin/true"], self.checkout, nested)
        (nested / "present").touch()
        redirected = self.checkout / "redirected"
        redirected.symlink_to(self.scratch, target_is_directory=True)
        metadata = self.checkout / ".git"
        metadata.mkdir()
        for output in (self.checkout, nested, redirected, metadata):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "构建输出"):
                permissions.contain_command(["/usr/bin/true"], self.checkout, self.scratch, writable_paths=[output])
        with self.assertRaisesRegex(ValueError, "额外只读授权"):
            permissions.contain_command(["/usr/bin/true"], self.checkout, self.scratch, readable_paths=[Path.home()])

    @unittest.skipUnless(sys.platform == "darwin", "依赖 macOS Seatbelt")
    def test_kernel_blocks_source_write_external_read_and_network_in_descendants(self):
        source = self.checkout / "source"
        source.write_text("source", encoding="utf-8")
        metadata = self.checkout / ".git"
        metadata.write_text("unreadable-fixture", encoding="utf-8")
        secret = self.root / "unapproved"
        secret.write_text("unreadable-fixture", encoding="utf-8")
        dependency = self.root / 'offline "dependency"'
        dependency.write_text("offline-fixture", encoding="utf-8")
        redirected = self.checkout / "link"
        redirected.symlink_to(secret)
        output = self.checkout / "approved-output"
        output.mkdir()
        try:
            permissions.contain_command(["/usr/bin/true"], self.checkout, self.scratch)
        except ValueError as exc:
            if os.environ.get("ORCA_TEST_REQUIRE_KERNEL") == "1":
                self.fail(str(exc))
            if "无法应用 macOS Seatbelt" not in str(exc):
                raise
            self.skipTest(str(exc))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            port = str(listener.getsockname()[1])
            network_check = ["/usr/bin/nc", "-z", "-w", "1", "127.0.0.1", port]
            subprocess.run(network_check, check=True, capture_output=True, timeout=3)
            command = [
                "/bin/sh", "-ec",
                '''
                denied() {
                    if "$@"; then
                        printf 'Expected denial for %s\n' "$*" >&2
                        exit 1
                    fi
                }
                test "$(/bin/cat source)" = source
                test "$(/bin/cat "$1")" = offline-fixture
                test -z "${ORCA_FIXTURE_TOKEN+x}"
                denied /bin/cat "$2"
                denied /bin/cat link
                denied /bin/cat .git
                denied /bin/sh -c 'printf denied > source'
                denied /bin/ln source "$TMPDIR/alias"
                denied /usr/bin/nc -z -w 1 127.0.0.1 "$3"
                printf scratch > "$TMPDIR/result"
                printf output > approved-output/result
                ''',
                "boundary-fixture", str(dependency), str(secret), port,
            ]
            with patch.dict(os.environ, {"ORCA_FIXTURE_TOKEN": "fixture-only"}):
                argv, env = permissions.contain_command(
                    command, self.checkout, self.scratch, [dependency], writable_paths=[output],
                )
            result = subprocess.run(argv, env=env, cwd=self.checkout, stdin=subprocess.DEVNULL,
                                    close_fds=True, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(source.read_text(encoding="utf-8"), "source")
        self.assertEqual((self.scratch / "result").read_text(encoding="utf-8"), "scratch")
        self.assertEqual((output / "result").read_text(encoding="utf-8"), "output")
        second_scratch = self.root / "second-scratch"
        second_scratch.mkdir(mode=0o700)
        second_command = ["/bin/sh", "-ec", "test -f approved-output/result; printf test >> approved-output/result"]
        argv, env = permissions.contain_command(
            second_command, self.checkout, second_scratch, writable_paths=[output], prepared_outputs=True,
        )
        subprocess.run(argv, env=env, cwd=self.checkout, stdin=subprocess.DEVNULL,
                       close_fds=True, check=True, timeout=10)
        self.assertEqual((output / "result").read_text(encoding="utf-8"), "outputtest")

    @unittest.skipUnless(sys.platform == "darwin", "依赖 macOS Seatbelt")
    def test_kernel_allow_loopback_permits_localhost_and_still_blocks_external_network(self):
        with self.assertRaisesRegex(ValueError, "allow_loopback"):
            permissions.contain_command(["/usr/bin/true"], self.checkout, self.scratch, allow_loopback="true")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            port = str(listener.getsockname()[1])
            command = [
                "/bin/sh", "-ec",
                '''
                /usr/bin/nc -z -w 1 127.0.0.1 "$1"
                if /usr/bin/nc -z -w 1 1.1.1.1 53; then
                    printf 'Expected external network denial\n' >&2
                    exit 1
                fi
                ''',
                "loopback-fixture", port,
            ]
            argv, env = permissions.contain_command(
                command, self.checkout, self.scratch, allow_loopback=True,
            )
            result = subprocess.run(argv, env=env, cwd=self.checkout, stdin=subprocess.DEVNULL,
                                    close_fds=True, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))


if __name__ == "__main__":
    unittest.main()
