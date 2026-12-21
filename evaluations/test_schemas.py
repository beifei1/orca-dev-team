"""用离线样例验证任务入参、原生回执转换和校验器退出码。

作者：wangzhichao
创建日期：2026-12-08
"""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


VALIDATOR = Path(__file__).resolve().parents[1] / "scripts" / "validate.py"


class SchemaTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.task_file = Path(directory.name) / "task.json"
        self.repo = {
            "repo_id": "fixture-repo",
            "source_ref": "refs/heads/integration",
            "base_sha": "a" * 40,
        }
        self.candidate = {**self.repo, "candidate_sha": "b" * 40}
        self.workspace = {"worktree_id": "fixture-worktree", "task_branch": "task/fixture"}
        self.target = {"target_branch": "integration", "target_head_sha": "c" * 40}
        self.spec = {
            "level": "L2",
            "project": "fixture-project",
            "role": "Verifier",
            "task_type": "code_review",
            "goal": "核验演示候选",
            "authorization": {"mode": "read_only", "scope": ["演示候选只读"]},
            "acceptance_criteria": ["复核目标变更"],
            "repositories": [self.candidate],
        }
        self.body = {
            "summary": "已完成演示检查",
            "verdict": "PASS",
            "evidence": [{"reference": "git diff", "observation": "仅观测示例变更"}],
            "repositories": [self.candidate],
        }

    def invoke(self, args, data):
        return subprocess.run(
            [sys.executable, str(VALIDATOR), *args],
            input=data,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=20,
        )

    def validate_input(self, data, native=False):
        args = ["input", "-"]
        if native:
            args.append("--native-task")
        return self.invoke(args, json.dumps(data, ensure_ascii=False))

    def task_row(self, spec):
        return {
            "id": "task_fixture",
            "run_id": "run_fixture",
            "spec": json.dumps(spec, ensure_ascii=False),
            "status": "ready",
        }

    def mail_row(self, body, outcome="succeeded"):
        return {
            "id": "msg_fixture",
            "type": "worker_done",
            "run_id": "run_fixture",
            "payload": json.dumps(
                {"taskId": "task_fixture", "dispatchId": "ctx_fixture", "outcome": outcome}
            ),
            "body": json.dumps(body, ensure_ascii=False),
        }

    def validate_result(self, body, *, outcome="succeeded", spec=None, mail=None):
        task = self.task_row(self.spec if spec is None else spec)
        self.task_file.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
        envelope = self.mail_row(body, outcome) if mail is None else mail
        return self.invoke(
            ["result", "-", "--task", str(self.task_file)],
            json.dumps(envelope, ensure_ascii=False),
        )

    def assert_passes(self, result):
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.startswith("OK:"), result.stdout)

    def assert_rejected(self, result, *expected):
        self.assertEqual(1, result.returncode, result.stderr)
        for text in expected:
            self.assertIn(text, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_input_before_and_after_native_task_creation(self):
        self.assert_passes(self.validate_input(self.spec))
        self.assert_passes(self.validate_input(self.task_row(self.spec), native=True))

    def test_legacy_native_task_and_receipt_remain_readable(self):
        legacy = {key: value for key, value in self.spec.items() if key != "level"}
        legacy["context"] = ["旧派单上下文条目"]
        body = {**self.body, "summary": "历史报告\n" * 1000}
        self.assert_passes(self.validate_input(self.task_row(legacy), native=True))
        self.assert_passes(self.validate_result(body, spec=legacy))

    def test_compact_spec_checks_actual_utf8_size_at_both_boundaries(self):
        spec = {**self.spec, "level": "L1", "context": ["file:报告" * 40] * 10}
        self.assert_rejected(self.validate_input(spec), "4096 UTF-8")
        self.assert_rejected(self.validate_input(self.task_row(spec), native=True), "4096 UTF-8")
        self.assert_rejected(self.validate_input({**self.spec, "context": ["整段说明"]}), "/context")
        self.assert_rejected(self.validate_input({**self.spec, "level": "L1",
                                                 "repositories": [self.candidate] * 2}), "/repositories")

    def test_compact_receipt_blocks_oversized_or_multiline_body(self):
        evidence = [{"reference": "file:sample.txt", "observation": "报" * 400}] * 4
        self.assert_rejected(self.validate_result({**self.body, "evidence": evidence}), "4096 UTF-8")
        self.assert_rejected(self.validate_result({**self.body, "summary": "结论\n执行日志"}), "/summary")
        spec_file = self.task_file.with_name("spec.json")
        spec_file.write_text(json.dumps(self.spec), encoding="utf-8")
        command = ["body", "-", "--spec", str(spec_file), "--outcome", "succeeded"]
        self.assert_passes(self.invoke(command, json.dumps(self.body)))
        self.assert_rejected(self.invoke(command, json.dumps({**self.body, "evidence": evidence})), "4096 UTF-8")

    def test_signal_allows_decisions_and_replies_and_rejects_status(self):
        signal = {"kind": "decision", "summary": "是否放行当前工作区？", "references": ["orca:dispatch/ctx_fixture"]}
        self.assert_passes(self.invoke(["signal", "-"], json.dumps(signal, ensure_ascii=False)))
        self.assert_rejected(self.invoke(["signal", "-"], json.dumps({**signal, "kind": "status"})), "/kind")
        oversized = {**signal, "summary": "问" * 350}
        self.assert_rejected(self.invoke(["signal", "-"], json.dumps(oversized, ensure_ascii=False)), "1024 UTF-8")

    def test_input_required_fields_and_native_task_id(self):
        for name in ("level", "project", "role", "task_type", "goal", "authorization", "acceptance_criteria"):
            with self.subTest(field=name):
                spec = {key: value for key, value in self.spec.items() if key != name}
                self.assert_rejected(self.validate_input(spec), name)
        task = self.task_row(self.spec)
        del task["id"]
        self.assert_rejected(self.validate_input(task, native=True), "/id")

    def test_input_rejects_unknown_enum_or_wrong_role_for_task(self):
        self.assert_rejected(self.validate_input({**self.spec, "task_type": "release"}), "/task_type")
        self.assert_rejected(self.validate_input({**self.spec, "role": "Coordinator"}), "/role")
        self.assert_rejected(self.validate_input({**self.spec, "role": "Analyst"}), "/role")

    def test_input_rejects_wrong_type_and_blank_text(self):
        self.assert_rejected(self.validate_input({**self.spec, "acceptance_criteria": "检查"}), "/acceptance_criteria")
        self.assert_rejected(self.validate_input({**self.spec, "goal": "  \n"}), "/goal")
        self.assert_rejected(self.validate_input({**self.spec, "taskId": "fake"}), "taskId")

    def test_input_read_only_analysis_can_omit_repo(self):
        spec = {**self.spec, "role": "Analyst", "task_type": "analysis"}
        del spec["repositories"]
        self.assert_passes(self.validate_input(spec))

    def test_input_design_review_requires_a_revision(self):
        spec = {**self.spec, "task_type": "design_review"}
        del spec["repositories"]
        self.assert_rejected(self.validate_input(spec), "revision_id")
        self.assert_passes(self.validate_input({**spec, "revision_id": "rev-fixture"}))
        self.assert_passes(self.validate_input({**spec, "revision_id": 42}))
        self.assert_rejected(self.validate_input({**spec, "revision_id": True}), "/revision_id")

    def test_input_plan_review_requires_a_reference_to_the_plan(self):
        spec = {**self.spec, "task_type": "plan_review"}
        del spec["repositories"]
        self.assert_rejected(self.validate_input(spec), "context")
        self.assert_passes(self.validate_input({**spec, "context": ["orca:item/locked-plan"]}))

    def test_input_code_verification_requires_a_candidate_per_repo(self):
        spec = {**self.spec, "level": "L3", "repositories": [self.candidate, self.repo]}
        self.assert_rejected(self.validate_input(spec), "/repositories/1", "candidate_sha")
        for sha in ("abc123", "b" * 40 + "\n", 42):
            with self.subTest(sha=sha):
                spec["repositories"] = [{**self.repo, "candidate_sha": sha}]
                self.assert_rejected(self.validate_input(spec), "/repositories/0/candidate_sha")
        spec["repositories"] = [{**self.repo, "candidate_sha": "B" * 64}]
        self.assert_passes(self.validate_input(spec))

    def test_input_write_authorization_baseline_and_worktree_lifecycle(self):
        spec = {**self.spec, "role": "Executor", "task_type": "implementation"}
        spec["repositories"] = [{**self.repo, "workspace_mode": "new"}]
        self.assert_rejected(self.validate_input(spec), "/authorization/mode")
        spec["authorization"] = {"mode": "authorized_write", "scope": ["演示工作区"]}
        self.assert_passes(self.validate_input(spec))
        spec["repositories"][0].update(self.workspace)
        self.assert_rejected(self.validate_input(spec), "worktree_id")
        spec["repositories"][0]["workspace_mode"] = "existing"
        self.assert_passes(self.validate_input(spec))
        del spec["repositories"][0]["worktree_id"]
        del spec["repositories"][0]["base_sha"]
        self.assert_rejected(self.validate_input(spec), "/repositories/0", "worktree_id", "base_sha")

    def test_input_merge_requires_target_head(self):
        spec = {
            **self.spec,
            "role": "Executor",
            "task_type": "merge",
            "authorization": {"mode": "authorized_write", "scope": ["演示目标分支"]},
            "repositories": [{**self.candidate, **self.workspace, **self.target}],
        }
        self.assert_passes(self.validate_input(spec))
        del spec["repositories"][0]["target_head_sha"]
        self.assert_rejected(self.validate_input(spec), "target_head_sha")

    def test_result_accepts_completed_negative_verdict(self):
        for verdict in ("PASS", "FAIL"):
            with self.subTest(verdict=verdict):
                self.assert_passes(self.validate_result({**self.body, "verdict": verdict}))

    def test_result_preserves_extra_native_fields_and_accepts_decoded_payload(self):
        mail = self.mail_row(self.body)
        mail["payload"] = {**json.loads(mail["payload"]), "reportPath": "/tmp/example.txt"}
        mail["created_at"] = "2026-12-08T00:00:00Z"
        self.assert_passes(self.validate_result(self.body, mail=mail))

    def test_result_missing_native_dispatch_and_outcome(self):
        for key in ("dispatchId", "outcome"):
            with self.subTest(field=key):
                mail = self.mail_row(self.body)
                payload = json.loads(mail["payload"])
                del payload[key]
                mail["payload"] = json.dumps(payload)
                self.assert_rejected(self.validate_result(self.body, mail=mail), key)

    def test_result_rejects_non_worker_done_and_prose_body(self):
        mail = self.mail_row(self.body)
        mail["type"] = "status"
        self.assert_rejected(self.validate_result(self.body, mail=mail), "/type", "worker_done")
        mail["type"] = "worker_done"
        mail["body"] = "历史自然语言回执"
        self.assert_rejected(self.validate_result(self.body, mail=mail), "/body", "JSON")

    def test_result_rejects_missing_illegal_and_mistyped_fields(self):
        body = {key: value for key, value in self.body.items() if key != "summary"}
        self.assert_rejected(self.validate_result(body), "summary")
        self.assert_rejected(self.validate_result(self.body, outcome="completed"), "/execution_status")
        self.assert_rejected(self.validate_result({**self.body, "verdict": "MAYBE"}), "/body/verdict")
        self.assert_rejected(self.validate_result({**self.body, "evidence": "证据"}), "/body/evidence")
        self.assert_rejected(self.validate_result({**self.body, "execution_status": "failed"}), "execution_status")

    def test_result_failure_requires_blocker_and_verifier_blocked_verdict(self):
        blocked = {"summary": "环境不可用", "evidence": [], "verdict": "BLOCKED"}
        self.assert_rejected(self.validate_result(blocked, outcome="failed"), "blocking_reason")
        blocked["blocking_reason"] = "演示环境未就绪"
        self.assert_passes(self.validate_result(blocked, outcome="failed"))
        blocked["verdict"] = "PASS"
        self.assert_rejected(self.validate_result(blocked, outcome="failed"), "/body/verdict")
        self.assert_rejected(self.validate_result({**self.body, "verdict": "BLOCKED"}), "/body/verdict")

    def test_result_success_requires_evidence_and_candidate(self):
        body = {**self.body, "evidence": [], "repositories": [self.repo]}
        self.assert_rejected(self.validate_result(body), "/body/evidence", "candidate_sha")

    def test_result_success_requires_an_applicable_revision(self):
        spec = {**self.spec, "revision_id": "rev-fixture"}
        self.assert_rejected(self.validate_result(self.body, spec=spec), "revision_id")
        body = {**self.body, "revision_id": "rev-fixture"}
        self.assert_passes(self.validate_result(body, spec=spec))
        spec = {**self.spec, "task_type": "design", "role": "Analyst"}
        body = {"summary": "已交付详设", "evidence": self.body["evidence"]}
        self.assert_rejected(self.validate_result(body, spec=spec), "revision_id")
        self.assert_passes(self.validate_result({**body, "revision_id": 42}, spec=spec))

    def test_result_investigation_uses_investigation_verdict(self):
        spec = {**self.spec, "role": "Analyst", "task_type": "investigation"}
        body = {"summary": "未复现问题", "evidence": self.body["evidence"], "verdict": "未复现"}
        self.assert_passes(self.validate_result(body, spec=spec))
        self.assert_rejected(self.validate_result({**body, "verdict": "PASS"}, spec=spec), "/body/verdict")

    def test_result_implementation_and_merge_require_actual_worktree_and_head(self):
        authorization = {"mode": "authorized_write", "scope": ["演示工作区"]}
        spec = {
            **self.spec, "role": "Executor", "task_type": "fix",
            "authorization": authorization, "repositories": [{**self.repo, "workspace_mode": "new"}],
        }
        body = {key: value for key, value in self.body.items() if key != "verdict"}
        self.assert_rejected(self.validate_result(body, spec=spec), "worktree_id")
        repo = {**self.candidate, **self.workspace}
        body["repositories"] = [repo]
        self.assert_passes(self.validate_result(body, spec=spec))
        repo.update(self.target)
        spec = {**spec, "task_type": "merge", "repositories": [copy.deepcopy(repo)]}
        self.assert_rejected(self.validate_result(body, spec=spec), "merged_head_sha")
        repo["merged_head_sha"] = self.candidate["candidate_sha"]
        self.assert_passes(self.validate_result(body, spec=spec))

    def test_input_rejects_malformed_json_duplicate_keys_and_nonfinite_values(self):
        for raw, error in (
            ('{"goal":', "JSON"),
            ('{"goal":"first","goal":"second"}', "重复字段"),
            ('{"goal":NaN}', "非法 JSON 值"),
        ):
            with self.subTest(raw=raw):
                self.assert_rejected(self.invoke(["input", "-"], raw), error)


if __name__ == "__main__":
    unittest.main()
