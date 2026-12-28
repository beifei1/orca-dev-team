"""用临时 Git 仓库和 Orca 测试替身验证质量门禁与派单边界。

作者：wangzhichao
创建日期：2026-12-08
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


GATE = Path(__file__).resolve().parents[1] / "scripts" / "quality_gate.py"


class QualityGateTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.repo = self.root / "repository"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "integration")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Gate Fixture")
        self.source = self.repo / "app" / "entry.txt"
        self.source.parent.mkdir()
        self.source.write_text("before\n", encoding="utf-8")
        self.base = self.commit()
        self.source.write_text("after\n", encoding="utf-8")
        self.candidate = self.commit()
        self.version = {
            "repo_id": "repo_fixture", "source_ref": "refs/heads/integration",
            "base_sha": self.base, "candidate_sha": self.candidate,
        }
        self.worktree_id = f"repo_fixture::{self.repo}"
        self.plan = {
            "run_id": "run_fixture", "task_id": "task_downstream",
            "evidence_tasks": ["task_producer"], "required_verification": [],
            "dispatch_worktree": self.worktree_id,
            "repositories": {
                "repo_fixture": {
                    **{key: value for key, value in self.version.items() if key != "repo_id"},
                    "check_worktree": self.worktree_id,
                    "allowed_paths": ["app/"], "protected_paths": ["app/shared/"], "approved_paths": [],
                    "build": [sys.executable, "-c", "print('fixture build')"],
                    "test": [sys.executable, "-c", "print('fixture test')"],
                },
            },
        }
        self.fixture = {
            "tasks": {}, "messages": {}, "dispatches": {}, "ready": True, "start_status": 0,
            "worktrees": {self.worktree_id: {"id": self.worktree_id, "repoId": "repo_fixture", "path": str(self.repo)}},
        }
        self.add_producer()
        self.fixture["tasks"]["task_downstream"] = self.task_row(
            "task_downstream", "test", "Verifier", self.version, "ready",
        )
        self.fixture_path = self.root / "native.json"
        self.plan_path = self.root / "gate.json"
        self.log_path = self.root / "commands.log"
        self.orca = self.root / "orca-fixture"
        self.orca.write_text(f"#!{sys.executable}\n" + """# Orca 原生命令测试替身，wangzhichao，2026-12-08。
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
if args[:2] != ["--environment", "local"]:
    sys.exit(70)
with Path(os.environ["GATE_FIXTURE_LOG"]).open("a") as log:
    print(json.dumps(args), file=log)
fixture = json.loads(Path(os.environ["GATE_FIXTURE"]).read_text())
verb = tuple(args[2:4])
if verb == ("orchestration", "task-list"):
    rows = fixture["tasks"].values()
    if "--ready" in args:
        rows = [row for row in rows if row["status"] == "ready" and fixture["ready"]]
    data = {"tasks": list(rows)}
elif verb == ("orchestration", "run-current"):
    data = {"run": {"id": fixture.get("current_run", "run_fixture")}}
elif verb == ("orchestration", "inbox"):
    data = {"messages": list(fixture["messages"].values())}
elif verb == ("orchestration", "dispatch-show"):
    data = {"dispatch": fixture["dispatches"][args[args.index("--task") + 1]]}
elif verb == ("orchestration", "worker-show"):
    dispatch_id = args[args.index("--dispatch") + 1]
    dispatch = next(d for d in fixture["dispatches"].values() if d["id"] == dispatch_id)
    data = {"dispatch": {"id": dispatch_id, "taskId": dispatch["task_id"],
                         "runId": dispatch["run_id"], "status": dispatch["status"]}}
elif verb == ("orchestration", "worker-list"):
    data = {"workers": [], "page": {"hasMore": False, "nextCursor": None}}
elif verb == ("worktree", "show"):
    name = args[args.index("--worktree") + 1].removeprefix("id:")
    data = {"worktree": fixture["worktrees"][name]}
elif verb == ("orchestration", "worker-start"):
    print(json.dumps({"ok": True, "result": {"dispatchId": "ctx_started"}}))
    sys.exit(fixture["start_status"])
else:
    sys.exit(71)
print(json.dumps({"ok": True, "result": data}))
""", encoding="utf-8")
        self.orca.chmod(0o700)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def task_row(self, task_id, kind, role, repo, status):
        return {
            "id": task_id, "run_id": "run_fixture", "status": status,
            "spec": json.dumps({
                "level": "L2",
                "task_type": kind, "role": role, "project": "fixture", "goal": "fixture",
                "authorization": {"mode": "read_only" if role == "Verifier" else "authorized_write", "scope": ["app/"]},
                "acceptance_criteria": ["fixture"], "repositories": [repo],
            }),
        }

    def report(self, task, body, outcome="succeeded"):
        task_id = task["id"]
        message = f"msg_{task_id}"
        dispatch = f"ctx_{task_id}"
        body = json.dumps(body)
        status = "completed" if outcome == "succeeded" else "failed"
        task.update({"status": status, "result": json.dumps({
            "messageId": message, "provenance": "worker_report", "outcome": outcome, "body": body,
        })})
        self.fixture["tasks"][task_id] = task
        self.fixture["messages"][message] = {
            "id": message, "type": "worker_done", "run_id": task["run_id"], "body": body,
            "payload": json.dumps({"taskId": task_id, "dispatchId": dispatch, "outcome": outcome}),
        }
        self.fixture["dispatches"][task_id] = {
            "id": dispatch, "task_id": task_id, "run_id": task["run_id"], "status": status,
        }

    def add_producer(self, candidate=None, invalid=False):
        candidate = candidate or self.candidate
        task = self.task_row("task_producer", "implementation", "Executor", {
            **self.version, "workspace_mode": "new"
        }, "completed")
        result = {
            "summary": "implemented", "repositories": [{
                **self.version, "candidate_sha": candidate,
                "worktree_id": self.worktree_id, "task_branch": "integration",
            }],
        }
        if not invalid:
            result["evidence"] = [{"reference": "fixture output", "observation": "passed"}]
        self.report(task, result)

    def add_merge_target(self, verdict=None):
        target = self.root / "merge-target"
        self.git("worktree", "add", "-q", "-b", "approved-target", str(target), self.base)
        target_id = f"repo_fixture::{target}"
        self.fixture["worktrees"][target_id] = {"id": target_id, "repoId": "repo_fixture", "path": str(target)}
        self.plan["dispatch_worktree"] = target_id
        task = self.task_row("task_downstream", "merge", "Executor", {
            **self.version, "worktree_id": self.worktree_id, "task_branch": "integration",
            "target_branch": "approved-target", "target_head_sha": self.base,
        }, "ready")
        self.fixture["tasks"]["task_downstream"] = task
        self.plan["required_verification"] = ["test"]
        self.add_code_review("task_review", self.version)
        if verdict:
            self.plan["evidence_tasks"].append("task_verifier")
            self.report(self.task_row("task_verifier", "test", "Verifier", self.version, "completed"), {
                "summary": "verified", "verdict": verdict, "repositories": [self.version],
                "evidence": [{"reference": "fixture", "observation": "tested"}],
            })

    def add_code_review(self, task_id, version):
        self.plan["evidence_tasks"].append(task_id)
        self.report(self.task_row(task_id, "code_review", "Verifier", version, "completed"), {
            "summary": "reviewed", "verdict": "PASS", "repositories": [version],
            "evidence": [{"reference": "fixture", "observation": "reviewed"}],
        })

    def invoke(self, mode="start"):
        self.fixture_path.write_text(json.dumps(self.fixture), encoding="utf-8")
        self.plan_path.write_text(json.dumps(self.plan), encoding="utf-8")
        self.log_path.write_text("", encoding="utf-8")
        runner = self.root / "gate_runner.py"
        runner.write_text("""# 门禁测试启动器，wangzhichao，2026-12-08。
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, sys.argv.pop(1))
import quality_gate
from harness_state import approval_id, connect, record_approval

root = Path(os.environ["GATE_FIXTURE"]).parent
quality_gate.DEFAULT_STATE = root / "launch.sqlite3"
quality_gate.contain_command = lambda argv, *args, **kwargs: (argv, os.environ.copy())
plan = json.loads((root / "gate.json").read_text())
fixture = json.loads((root / "native.json").read_text())
roles = {}
for name, types, mode in [
    ("Executor", ["merge"], "authorized_write"), ("Verifier", ["code_review", "test"], "read_only")
]:
    roles[name] = {"task_types": types, "authorization_modes": [mode], "agents": ["fixture-agent"],
                   "environments": ["local"]}
policy = {
    "local_worker_dispatch_enabled": fixture.get("dispatch_enabled", True),
    "projects": {"fixture": {"project": "fixture", "repositories": list(plan["repositories"]), "roles": roles,
                             "merge_approvers": {"orca": ["owner"]}}},
    "validation": fixture.get("validation", {
        repo_id: {"commands": [{name: [sys.executable, "-c", f"print('fixture {name}')"]
                                for name in ("build", "test")}]}
        for repo_id in plan["repositories"]
    } if json.loads(fixture["tasks"][plan["task_id"]]["spec"])["task_type"] == "merge" else {}),
    "budgets": {"timezone": "Asia/Shanghai", "team_daily_launches": 100, "project_daily_launches": 100},
}
if fixture.get("pause_after_verification"):
    policies = iter([policy, {**policy, "local_worker_dispatch_enabled": False}])
    quality_gate.read_policy = lambda: next(policies)
else:
    quality_gate.read_policy = lambda: policy
task = fixture["tasks"][plan["task_id"]]
spec = json.loads(task["spec"])
if spec["task_type"] == "merge":
    with connect(quality_gate.DEFAULT_STATE) as db:
        record_approval(db, approval_id(task["run_id"], task["id"], spec), "owner", "orca", "fixture", "approved")
sys.exit(quality_gate.main())
""", encoding="utf-8")
        args = [sys.executable, str(runner), str(GATE.parent), mode, "--plan", str(self.plan_path)]
        if mode == "start":
            args += ["--agent", "fixture-agent"]
        env = {
            **os.environ, "ORCA_CLI_COMMAND": str(self.orca), "GATE_FIXTURE": str(self.fixture_path),
            "GATE_FIXTURE_LOG": str(self.log_path),
        }
        return subprocess.run(args, capture_output=True, text=True, timeout=30, env=env)

    def starts(self):
        return [line for line in self.log_path.read_text().splitlines() if "worker-start" in line]

    def assert_blocked(self, expected):
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(expected, result.stderr)
        self.assertEqual(self.starts(), [])

    def test_passing_gate_starts_exact_task_once(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fixture build", result.stderr)
        self.assertIn("fixture test", result.stderr)
        self.assertEqual(len(self.starts()), 1)
        args = json.loads(self.starts()[0])
        self.assertEqual(args[args.index("--task") + 1], "task_downstream")
        self.assertEqual(args[args.index("--worktree") + 1], f"id:{self.worktree_id}")

    def test_other_native_run_cannot_start_gate(self):
        self.fixture["current_run"] = "run_other"
        self.assert_blocked("请回原研发支线")

    def test_check_reports_without_starting(self):
        result = self.invoke("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["candidates"]["repo_fixture"], self.candidate)
        self.assertEqual(self.starts(), [])

    def test_pause_blocks_start_but_allows_read_only_gate_entry(self):
        self.fixture["dispatch_enabled"] = False
        self.assert_blocked("派单已暂停")
        self.assertEqual(self.invoke("check").returncode, 0)

    def test_pause_during_verification_blocks_start(self):
        self.fixture["pause_after_verification"] = True
        self.assert_blocked("派单已暂停")

    def test_check_for_delivery_without_downstream_task(self):
        self.plan["task_id"] = "task_producer"
        del self.plan["dispatch_worktree"]
        result = self.invoke("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["task_id"], "task_producer")
        self.assertEqual(self.starts(), [])
        self.assert_blocked("派单检查需要")

    def test_l3_delivery_requires_review_for_the_same_candidate(self):
        producer = self.fixture["tasks"]["task_producer"]
        producer["spec"] = json.dumps({**json.loads(producer["spec"]), "level": "L3"})
        self.plan["task_id"] = "task_producer"
        result = self.invoke("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("缺少 code_review 的同候选证据", result.stderr)
        self.add_code_review("task_review", self.version)
        result = self.invoke("check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_final_gate_accepts_completed_native_text_follow_up(self):
        self.plan["task_id"] = "task_producer"
        follow_up = self.task_row("task_follow_up", "analysis", "Analyst", self.version, "completed")
        follow_up["spec"] = "补正原 Task 的结构化回执"
        self.report(follow_up, {"summary": "supplement"})
        dispatch = self.fixture["dispatches"]["task_follow_up"]
        dispatch["follow_up_of_dispatch_id"] = "ctx_task_producer"
        result = self.invoke("check")
        self.assertEqual(result.returncode, 0, result.stderr)

        # 补正 Task 不能当作候选证据，也不能掩盖普通或损坏的 Task spec。
        self.plan["evidence_tasks"].append("task_follow_up")
        result = self.invoke("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("JSON 无效", result.stderr)
        self.plan["evidence_tasks"].remove("task_follow_up")

        del dispatch["follow_up_of_dispatch_id"]
        result = self.invoke("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("原生 follow-up 证据", result.stderr)

        dispatch["follow_up_of_dispatch_id"] = "ctx_task_producer"
        follow_up["spec"] = '{"task_type": "fix"'
        result = self.invoke("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("JSON 无效", result.stderr)

    def test_bad_receipt_and_stale_candidate_never_start(self):
        self.add_producer(invalid=True)
        self.assert_blocked("evidence")
        self.add_producer(candidate=self.base)
        self.assert_blocked("候选不匹配")

    def test_forged_dispatch_and_unready_task_never_start(self):
        self.fixture["dispatches"]["task_producer"]["id"] = "other_dispatch"
        self.assert_blocked("当前 Dispatch 不一致")
        self.fixture["dispatches"]["task_producer"]["id"] = "ctx_task_producer"
        self.fixture["ready"] = False
        self.assert_blocked("目标 Task 未就绪")

    def test_build_failure_and_test_failure_never_start(self):
        profile = self.plan["repositories"]["repo_fixture"]
        build = profile["build"]
        profile["build"] = [sys.executable, "-c", "raise SystemExit(9)"]
        self.assert_blocked("build 退出码 9")
        profile["build"] = build
        profile["test"] = [sys.executable, "-c", "raise SystemExit(8)"]
        self.assert_blocked("test 退出码 8")

    def test_timeout_and_new_untracked_file_never_start(self):
        profile = self.plan["repositories"]["repo_fixture"]
        profile["timeout_seconds"] = 1
        profile["build"] = [sys.executable, "-c", "import time; time.sleep(10)"]
        self.assert_blocked("timed out")
        profile["build"] = [sys.executable, "-c", "from pathlib import Path; Path('leftover').touch()"]
        self.assert_blocked("未跟踪文件")

    def test_scope_checks_both_sides_of_rename_and_sql_approval(self):
        old = self.source
        new = self.repo / "app" / "schema.sql"
        old.rename(new)
        self.candidate = self.commit()
        self.version["candidate_sha"] = self.candidate
        self.fixture["tasks"]["task_downstream"] = self.task_row("task_downstream", "test", "Verifier", self.version, "ready")
        self.add_producer()
        policy = self.plan["repositories"]["repo_fixture"]
        policy["candidate_sha"] = self.candidate
        policy["allowed_paths"] = ["app/schema.sql"]
        self.assert_blocked("超出白名单")
        policy["allowed_paths"] = ["app/"]
        self.assert_blocked("缺少事前批准")
        policy["approved_paths"] = ["app/schema.sql"]
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_merge_requires_independent_pass_when_configured(self):
        self.add_merge_target()
        self.assert_blocked("缺少 test 的同候选证据")

    def test_merge_requires_registered_commands_and_review(self):
        self.add_merge_target("PASS")
        self.plan["evidence_tasks"].remove("task_review")
        self.assert_blocked("缺少 code_review 的同候选证据")
        self.plan["evidence_tasks"].append("task_review")
        self.fixture["validation"] = {}
        self.assert_blocked("缺少登记的构建与测试命令")
        del self.fixture["validation"]
        self.plan["repositories"]["repo_fixture"]["test"] = ["/usr/bin/true"]
        self.assert_blocked("不在项目验证配置中")

    def test_final_gate_requires_review_for_a_protected_change_even_if_plan_omits_it(self):
        self.plan["task_id"] = "task_producer"
        self.plan["repositories"]["repo_fixture"]["protected_paths"] = ["app/"]
        self.plan["repositories"]["repo_fixture"]["approved_paths"] = ["app/"]
        result = self.invoke("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("缺少 code_review 的同候选证据", result.stderr)

    def test_business_fail_with_native_succeeded_never_starts_merge(self):
        self.add_merge_target("FAIL")
        self.assert_blocked("业务结论为 FAIL")

    def test_joint_test_requires_one_pass_for_entire_candidate_set(self):
        self.add_merge_target("PASS")
        another = self.root / "another"
        self.git("clone", "-q", "--no-hardlinks", str(self.repo), str(another))
        another_id = f"repo_another::{another}"
        self.fixture["worktrees"][another_id] = {"id": another_id, "repoId": "repo_another", "path": str(another)}
        self.plan["repositories"]["repo_another"] = {
            **self.plan["repositories"]["repo_fixture"], "check_worktree": another_id,
        }
        other_version = {**self.version, "repo_id": "repo_another"}
        proof = [{"reference": "fixture", "observation": "verified"}]
        self.report(self.task_row("task_other_producer", "fix", "Executor", {
            **other_version, "workspace_mode": "new",
        }, "completed"), {
            "summary": "implemented", "evidence": proof, "repositories": [{
                **other_version, "worktree_id": another_id, "task_branch": "integration",
            }],
        })
        self.report(self.task_row("task_other_test", "test", "Verifier", other_version, "completed"), {
            "summary": "tested separately", "verdict": "PASS", "evidence": proof, "repositories": [other_version],
        })
        self.plan["evidence_tasks"].extend(("task_other_producer", "task_other_test"))
        self.add_code_review("task_other_review", other_version)
        candidate = self.plan["repositories"].pop("repo_another")
        self.assert_blocked("缺少当前 Run 的候选仓库：repo_another")
        self.plan["repositories"]["repo_another"] = candidate
        self.plan["required_verification"] = []
        self.assert_blocked("缺少覆盖完整候选组合的联调 PASS")
        joint = self.task_row("task_joint_test", "test", "Verifier", self.version, "completed")
        spec = json.loads(joint["spec"])
        spec["level"] = "L3"
        spec["repositories"].append(other_version)
        joint["spec"] = json.dumps(spec)
        self.report(joint, {
            "summary": "joint test", "verdict": "PASS", "evidence": proof,
            "repositories": [self.version, other_version],
        })
        self.plan["evidence_tasks"].append("task_joint_test")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_merge_preflights_target_head(self):
        self.add_merge_target("PASS")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.fixture["tasks"]["task_downstream"]
        spec = json.loads(target["spec"])
        spec["repositories"][0]["target_head_sha"] = self.candidate
        target["spec"] = json.dumps(spec)
        self.assert_blocked("HEAD 不符")

    def test_native_start_failure_requests_no_automatic_retry(self):
        self.fixture["start_status"] = 1
        result = self.invoke()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("写锁保留", result.stderr)
        self.assertEqual(len(self.starts()), 1)


if __name__ == "__main__":
    unittest.main()
