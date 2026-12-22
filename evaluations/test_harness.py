"""验证派单预算、写锁、审批归并及原请求恢复的失败边界。

作者：wangzhichao
创建日期：2026-12-08
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import feishu
import harness
import harness_state as state
import maintenance
import monitoring


class HarnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state.sqlite3"
        with state.connect(self.path):
            pass
        self.spec = {"role": "Executor", "project": "demo", "repositories": [{"repo_id": "repo"}]}
        self.key = ("run_demo", "task_demo", "")
        self.budget = {"team_daily_launches": 20, "project_daily_launches": 20, "timezone": "Asia/Shanghai"}

    def reserve(self, db, key=None, *, spec=None, approval=None, previous=()):
        state.reserve(db, key or self.key, spec or self.spec, ["orca", "worker-start"], list(previous),
                      self.budget, approval)

    def test_feishu_cli_fails_closed_without_session(self):
        result = subprocess.run([sys.executable, "-B", state.__file__, "verify-webhook"],
                                env={}, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn("缺少当前 Orca 会话标识", result.stderr)

    def test_feishu_verifies_trigger_and_original_message(self):
        home = self.path.parent
        name = "webhook-calls/call_test.untrusted.json"
        (home / name).parent.mkdir()
        body = {"type": "im.message.receive_v1", "sender_type": "user", "sender_id": "ou_User",
                "chat_id": "oc_Test", "message_id": "om_Test", "content": "测试"}
        (home / name).write_text(json.dumps({"payload": {"receivedAt": 42, "body": {"value": body}}}))
        run = {"automationId": feishu.FEISHU_AUTOMATION, "trigger": "event", "scheduledFor": 42,
               "chatSessionId": "current", "event": {"source": "webhook", "event": "call",
               "webhook": {"callId": "call_test", "file": name}}}
        original = {"message_id": "om_Test", "chat_id": "oc_Test", "msg_type": "text", "root_id": "om_root",
                    "body": {"content": json.dumps({"text": "测试"})},
                    "sender": {"sender_type": "user", "id": "ou_User", "tenant_key": "tenant"}}
        runs = {"result": {"runs": [run]}}
        message = {"data": {"items": [original]}}
        with patch.dict(os.environ, ORCA_AGENT_SESSION_ID="orca_session_id:current"), \
                patch.object(feishu, "BOT_HOME", home), patch.object(feishu, "native_json") as native:
            native.side_effect = [runs, message]
            verified = feishu.verify_webhook()
            self.assertEqual(verified["tenant"], "tenant")
            self.assertEqual(verified["related_messages"], ["om_root"])
            self.assertEqual(verified["message"], verified["message_id"])
            for changed in ({"trigger": "manual"}, {"automationId": "other"}, {"scheduledFor": 43}):
                with self.assertRaises(ValueError):
                    feishu.event_message({**run, **changed})
            for changed in ({"deleted": True}, {"chat_id": "oc_Other"}, {"sender": {**original["sender"], "id": "ou_Other"}},
                            {"body": {"content": json.dumps({"text": "changed"})}}):
                native.side_effect = [{"data": {"items": [{**original, **changed}]}}]
                with self.assertRaises(ValueError):
                    feishu.event_message(run)
            native.side_effect = [{"result": {"runs": [run, run]}}]
            with self.assertRaises(ValueError):
                feishu.verify_webhook()

    def test_feishu_approval_check_and_deduplication(self):
        run = "run_123456789abc"
        key = ("feishu", "tenant", "oc_Test", "om_Test")
        with state.connect(self.path) as db:
            state.bind_event(db, key, state.claim_event(db, key)["token"], run)
            self.assertFalse(state.claim_event(db, key)["claimed"])
            route, = state.claim_routes(db, run)
            self.assertEqual(route["source"], "feishu")
            self.assertNotIn("token", route)
        calls = []

        def native(command, *args, **kwargs):
            if command == ("lark-cli",):
                calls.append(args)
                return {"ok": True}
            self.assertEqual(command, feishu.ORCA)
            if args[:2] == ("orchestration", "gate-list"):
                return {"result": {"runId": run, "gates": [{"id": "gate_test", "status": "pending"}]}}
            return {"result": {}}

        with patch.object(feishu, "native_json", side_effect=native):
            self.assertEqual(feishu.notify_approvals(self.path, "", check=True),
                             {"pending": 1, "sent": 0, "errors": []})
            self.assertFalse(calls)
            self.assertEqual(feishu.notify_approvals(self.path, "")["sent"], 1)
            self.assertEqual(feishu.notify_approvals(self.path, "")["sent"], 0)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:4], ("im", "+messages-reply", "--message-id", "om_Test"))

    def test_intake_routes_only_verified_related_messages_in_same_scope(self):
        source = "feishu"
        scope = (source, "tenant", "chat")
        ref = {"source": source, "tenant": "tenant", "chat": "chat", "verified": True,
               "message": "next", "related_messages": ["first"]}
        run = "run_aaaaaaaaaaaa"
        with state.connect(self.path) as db:
            first = (*scope, "first")
            self.assertEqual(feishu.intake_context(ref, self.path)["route"], "unmatched")
            token = state.claim_event(db, first)["token"]
            self.assertEqual(feishu.intake_context(ref, self.path)["route"], "check")
            state.bind_event(db, first, token, run)
            result = feishu.intake_context(ref, self.path)
            self.assertEqual((result["route"], result["run_id"], result["analysis_role"]),
                             ("follow_up", run, "Analyst"))
            for change in ({"chat": "other"}, {"tenant": "other"}, {"related_messages": []}):
                self.assertEqual(feishu.intake_context({**ref, **change}, self.path)["route"], "unmatched")
            other = (source, "tenant", "other", "next")
            with self.assertRaisesRegex(ValueError, "其他渠道"):
                state.bind_event(db, other, state.claim_event(db, other)["token"], run)
            follow = (*scope, "next")
            state.bind_event(db, follow, state.claim_event(db, follow)["token"], run)
            self.assertEqual(feishu.intake_context(ref, self.path)["route"], "duplicate")
            with self.assertRaises(ValueError):
                feishu.intake_context({**ref, "verified": False}, self.path)
            with self.assertRaises(ValueError):
                feishu.intake_context({**ref, "source": "unsupported"}, self.path)

    def test_registry_membership_does_not_grant_dispatch_permission(self):
        allowed = "4dc5d9ef-ad96-4ff0-aa40-f16a4a3f138e"
        registered_only = "ff24503f-17db-4ef9-8f93-7679ff532082"
        outside = "bbeda606-d4d7-45bb-844b-842912772738"
        config = self.path.parent / "harness.json"
        policy = {
            "local_worker_dispatch_enabled": True,
            "projects": {"demo": {"project": "demo", "repositories": [allowed], "roles": {
                "Verifier": {"task_types": ["test"], "agents": ["codex"],
                             "authorization_modes": ["read_only"], "environments": ["local"]},
            }}},
            "validation": {},
            "budgets": self.budget,
        }
        registry = {"demo": {"repositories": {allowed: {}, registered_only: {}}},
                    "other": {"repositories": {outside: {}}}}
        spec = {"project": "demo", "role": "Verifier", "task_type": "test",
                "authorization": {"mode": "read_only", "scope": ["fixture"]}}
        with patch.object(harness, "POLICY_PATH", config), patch.object(harness, "read_registry", return_value=registry):
            config.write_text(json.dumps(policy), encoding="utf-8")
            project = harness.project_policy(harness.read_policy(), "demo")
            spec["repositories"] = [{"repo_id": allowed}]
            harness.assert_admission(project, spec, "codex", [allowed])
            spec["repositories"] = [{"repo_id": registered_only}]
            with self.assertRaisesRegex(ValueError, "未列入项目白名单"):
                harness.assert_admission(project, spec, "codex", [registered_only])
            policy["projects"]["demo"]["repositories"].append(outside)
            config.write_text(json.dumps(policy), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "权限白名单引用未登记"):
                harness.read_policy()

    def test_duplicate_event_is_claimed_once_and_binds_one_run(self):
        key = ("feishu", "tenant", "chat", "msg")

        def claim(_):
            with state.connect(self.path) as db:
                return state.claim_event(db, key)

        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(claim, range(16)))
        winners = [row for row in rows if row["claimed"]]
        self.assertEqual(len(winners), 1)
        token = winners[0]["token"]
        with state.connect(self.path) as db:
            self.assertEqual(state.bind_event(db, key, token, "run_a")["run_id"], "run_a")
            self.assertEqual(state.claim_event(db, key), {"claimed": False, "run_id": "run_a"})
            with self.assertRaisesRegex(ValueError, "另外的 Run"):
                state.bind_event(db, key, token, "run_b")
            self.assertTrue(state.claim_event(db, ("feishu", "other", "chat", "msg"))["claimed"])

    def test_repository_write_lock_serializes_across_runs(self):
        def reserve(index):
            with state.connect(self.path) as db:
                try:
                    self.reserve(db, (f"run_{index}", "task", ""))
                except ValueError as exc:
                    return str(exc)
            return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(reserve, range(16)))
        self.assertEqual(results.count(None), 1)
        self.assertTrue(all("写锁" in result for result in results if result))

    def test_daily_budget_is_in_same_transaction_as_claim(self):
        self.budget["project_daily_launches"] = 1
        with state.connect(self.path) as db:
            self.reserve(db)
            for transition in ("unknown", "settled"):
                state.update_attempt(db, self.key, transition)
                with self.assertRaisesRegex(ValueError, "启动次数预算"):
                    self.reserve(db, ("run_two", "task_two", ""))

    def test_approval_is_version_bound_and_conflict_blocks_launch(self):
        scope = {"task_type": "merge", "project": "demo", "authorization": {"scope": ["src/"]},
                 "repositories": [{"repo_id": "repo", "candidate_sha": "AB", "target_head_sha": "CD"}]}
        current = state.approval_id("run_demo", "task_demo", scope)
        self.assertNotEqual(current, state.approval_id("run_demo", "task_other", scope))
        scope["repositories"][0]["target_head_sha"] = "EF"
        other = state.approval_id("run_demo", "task_demo", scope)
        self.assertNotEqual(current, other)
        with state.connect(self.path) as db:
            state.record_approval(db, current, "authorizer", "orca", "item_1", "approved")
            state.record_approval(db, current, "authorizer", "feishu", "msg_1", "approved")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 1)
            with self.assertRaisesRegex(ValueError, "缺少"):
                self.reserve(db, approval=other)
            with self.assertRaisesRegex(ValueError, "批准人未列入"):
                state.reserve(db, self.key, self.spec, ["orca"], [], self.budget, current,
                              approvers={"feishu": ["authorizer"]})
            state.record_approval(db, current, "authorizer", "feishu", "msg_2", "denied")
            with self.assertRaisesRegex(ValueError, "缺少"):
                self.reserve(db, approval=current)

    def test_unknown_start_freezes_repository_even_after_restart(self):
        with state.connect(self.path) as db:
            self.reserve(db)
            state.update_attempt(db, self.key, "unknown", request_id="req_1")
        with state.connect(self.path) as db, patch.object(harness, "worker_ids", return_value=[]):
            after = harness.reconcile(db, ["orca"], state.get_attempt(db, self.key))
            self.assertEqual(after["state"], "unknown")
            self.assertEqual(after["request_id"], "req_1")
            with self.assertRaisesRegex(ValueError, "写锁"):
                self.reserve(db, ("run_other", "task_other", ""))

    def test_scheduled_precheck_and_monitor_read_a_closed_wal_database(self):
        with state.connect(self.path) as db:
            self.reserve(db)
        self.assertFalse(Path(f"{self.path}-shm").exists())
        self.assertTrue(maintenance.has_monitoring_work(self.path))
        self.assertEqual(monitoring.tracked_dispatches(self.path, None)[0]["state"], "reserved")
        with state.read_state(self.path) as db, self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
            db.execute("DELETE FROM dispatches")

    def test_resource_release_only_unlocks_the_owning_settled_dispatch(self):
        native = {
            "dispatch": {"id": "ctx_new", "taskId": self.key[1], "runId": self.key[0], "status": "completed"},
            "observation": {"exactWorker": False},
            "projection": {
                "dispatchId": "ctx_new", "taskId": self.key[1], "runId": self.key[0],
                "liveness": {"verdict": "exited", "source": "resource_release"},
                "evidence": {"durable": True},
                "resource": {"ownerDispatchId": "ctx_other", "state": "released",
                             "releaseState": "released", "terminalState": "released"},
            },
        }
        with state.connect(self.path) as db, patch.object(harness, "orca_read", return_value=native):
            self.reserve(db)
            attempt = state.update_attempt(db, self.key, "started", dispatch_id="ctx_new")
            self.assertEqual(harness.reconcile(db, ["orca"], attempt)["state"], "started")
            native["projection"]["resource"]["ownerDispatchId"] = "ctx_new"
            native["projection"]["evidence"]["durable"] = False
            self.assertEqual(harness.reconcile(db, ["orca"], attempt)["state"], "started")
            native["projection"]["evidence"]["durable"] = True
            self.assertEqual(harness.reconcile(db, ["orca"], attempt)["state"], "settled")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM repo_locks").fetchone()[0], 0)

    def test_recovery_adopts_only_new_dispatch_and_exact_exit_releases_lock(self):
        native = {
            "dispatch": {"id": "ctx_new", "taskId": "task_demo", "runId": "run_demo", "status": "completed"},
            "observation": {"exactWorker": False},
            "projection": {"liveness": {"verdict": "exited"}},
        }
        with state.connect(self.path) as db:
            self.reserve(db, previous=["ctx_old"])
            state.update_attempt(db, self.key, "unknown")
            with (
                patch.object(harness, "worker_ids", return_value=["ctx_new", "ctx_old"]),
                patch.object(harness, "orca_read", return_value=native),
            ):
                after = harness.reconcile(db, ["orca"], state.get_attempt(db, self.key))
                self.assertEqual(after["dispatch_id"], "ctx_new")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM repo_locks").fetchone()[0], 1)
                native["observation"]["exactWorker"] = True
                after = harness.reconcile(db, ["orca"], after)
                self.assertEqual(after["state"], "settled")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM repo_locks").fetchone()[0], 0)

    def test_native_indeterminate_request_is_retained_and_replayed_once(self):
        failed = subprocess.CompletedProcess([], 1, json.dumps({
            "ok": False, "error": {"requestId": "req_native"},
        }), "")
        recovered = subprocess.CompletedProcess([], 0, json.dumps({
            "ok": True, "result": {"dispatchId": "ctx_restored"},
        }), "")
        options = type("Args", (), {"mode": "replay", "run": self.key[0], "task": self.key[1], "retry_of": None})()
        with state.connect(self.path) as db, patch.object(harness, "read_policy", return_value={
            "local_worker_dispatch_enabled": True,
        }):
            self.reserve(db)
            with patch.object(harness.subprocess, "run", return_value=failed):
                self.assertEqual(harness.send_launch(db, self.key, ["orca", "worker-start"]), 3)
            with (
                patch.object(harness, "worker_ids", return_value=[]),
                patch.object(harness, "orca_read", return_value={"requestId": "req_native", "state": "absent"}),
            ):
                with self.assertRaisesRegex(ValueError, "缺少可回放"):
                    harness.handle(options, db, ["orca"])
            with (
                patch.object(harness, "worker_ids", return_value=[]),
                patch.object(harness, "orca_read", return_value={"requestId": "req_native", "state": "completed"}),
                patch.object(harness.subprocess, "run", return_value=recovered) as command,
            ):
                self.assertEqual(harness.handle(options, db, ["orca"]), 0)
                self.assertEqual(command.call_args.args[0], ["orca", "worker-start", "--retry-request", "req_native"])
            self.assertEqual(state.get_attempt(db, self.key)["dispatch_id"], "ctx_restored")

    def test_dispatch_pause_blocks_launch_and_replay(self):
        policy = {"local_worker_dispatch_enabled": False}
        options = type("Args", (), {"mode": "replay", "run": self.key[0], "task": self.key[1], "retry_of": None})()
        with state.connect(self.path) as db, patch.object(harness, "read_policy", return_value=policy):
            with self.assertRaisesRegex(ValueError, "派单已暂停"):
                harness.launch(db, ["orca"], options, self.spec, policy, gated=True)
            self.reserve(db)
            state.update_attempt(db, self.key, "unknown", request_id="req_1")
            with patch.object(harness, "worker_ids", return_value=[]), patch.object(harness, "send_launch") as start:
                with self.assertRaisesRegex(ValueError, "派单已暂停"):
                    harness.handle(options, db, ["orca"])
                start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
