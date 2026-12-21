"""验证派单预算、写锁、审批归并及原请求恢复的失败边界。

作者：wangzhichao
创建日期：2026-12-08
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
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
import weixin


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

    def test_weixin_approval_requires_verified_owner_and_bound_run(self):
        run = "run_012345abcdef"
        key = ("weixin", "tenant", "owner", "msg_approve")
        report = {"verified": True, "source": "weixin", "tenant": key[1],
                  "chat": key[2], "sender_id": key[2], "message": key[3],
                  "reply_status": "pending"}
        with state.connect(self.path) as db, patch.object(weixin, "verify_message", return_value=report):
            with self.assertRaises(ValueError):
                harness.verify_weixin_approval(db, run, key[2], key[3])
            state.bind_event(db, key, state.claim_event(db, key)["token"], run)
            harness.verify_weixin_approval(db, run, key[2], key[3])
            with self.assertRaises(ValueError):
                harness.verify_weixin_approval(db, "run_999999999999", key[2], key[3])
            with self.assertRaises(ValueError):
                harness.verify_weixin_approval(db, run, "another-owner", key[3])
            with patch.object(weixin, "verify_message", return_value={**report, "reply_status": "delivered"}):
                with self.assertRaises(ValueError):
                    harness.verify_weixin_approval(db, run, key[2], key[3])

    def test_weixin_approval_record_can_be_used_by_version_bound_dispatch(self):
        actor = "owner"
        scope = {**self.spec, "authorization": {"mode": "authorized_write", "scope": ["merge", "push"]}}
        action = state.approval_id("run_demo", "task_demo", scope)
        with state.connect(self.path) as db:
            state.record_approval(db, action, actor, "weixin", "msg_approve", "approved")
            with self.assertRaises(ValueError):
                state.reserve(db, self.key, scope, ["orca"], [], self.budget, action,
                              approvers={"weixin": ["other"]})
            with self.assertRaises(ValueError):
                state.reserve(db, self.key, scope, ["orca"], [], self.budget,
                              state.approval_id("run_demo", "task_demo", {**scope, "authorization": {"mode": "authorized_write", "scope": ["merge"]}}),
                              approvers={"weixin": [actor]})
            state.reserve(db, self.key, scope, ["orca"], [], self.budget, action,
                          approvers={"weixin": [actor]})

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

    @contextmanager
    def weixin_state(self):
        home = self.path.parent / "weixin"
        home.mkdir()
        for name, value in {"account.json": {"accountId": "bot@im.bot", "ownerUserId": "owner@im.wechat",
                                             "botToken": "secret"},
                            "config.json": {"terminalHandle": "term_bridge"},
                            "pending-reqs.json": {"msg_new": {"fromUserId": "owner@im.wechat"}},
                            "delivered-reqs.json": {"msg_done": 1}}.items():
            (home / name).write_text(json.dumps(value))
        with patch.object(weixin, "STATE", home), patch.object(weixin, "RECEIPTS", home.parent / "receipts"):
            yield home

    def test_weixin_verifies_bridge_owner_session_and_replied_state(self):
        mail = {"id": "msg_new", "from_handle": "term_bridge", "type": "question",
                "to_handle": "orca_session_id:home", "subject": "微信: 进度"}
        with self.weixin_state():
            report = weixin.verify_message("msg_new", "home", lambda: [mail])
            self.assertEqual((report["source"], report["tenant"], report["chat"], report["replied"]),
                             ("weixin", "bot@im.bot", "owner@im.wechat", False))
            self.assertNotIn("secret", json.dumps(report))
            done = {**mail, "id": "msg_done"}
            self.assertTrue(weixin.verify_message("msg_done", "home", lambda: [done])["replied"])
            for changed, session in (({"from_handle": "term_other"}, "home"), ({}, "other_chat"), ({}, " "),
                                     ({"type": "status"}, "home"), ({"subject": "飞书"}, "home"),
                                     ({"id": "msg_unknown"}, "home"), ({"id": "msg_invalid_id"}, "home")):
                row = {**mail, **changed}
                with self.assertRaises(ValueError):
                    weixin.verify_message(row["id"], session, lambda row=row: [row])
            with self.assertRaises(ValueError):
                weixin.verify_message("msg_new", "home", lambda: [mail, mail])
            self.assertEqual(weixin.target("bot@im.bot", "owner@im.wechat"), ("weixin", "owner@im.wechat"))
            self.assertEqual(weixin.target("bot@im.bot", "stranger@im.wechat"), ())
            with self.assertRaisesRegex(ValueError, "绑定属主"):
                weixin.push("stranger@im.wechat", "x")

    def test_weixin_verifies_only_connected_bridge_titles_for_drift(self):
        mail = {"id": "msg_new", "from_handle": "term_rotated", "type": "question",
                "to_handle": "orca_session_id:home", "subject": "微信: 进度"}
        terminal = {"handle": "term_rotated", "connected": True, "title": "WeChat Bridge"}
        with self.weixin_state() as home:
            def verify(rows):
                return weixin.verify_message("msg_new", "home", lambda: [mail], lambda: rows)

            report = verify([terminal])
            self.assertEqual((report["from_handle"], report["bridge_source"], report["bridge_online"]),
                             ("term_rotated", "auto", True))
            (home / "config.json").unlink()
            self.assertTrue(verify([terminal])["verified"])
            for rows in ([], [terminal, terminal], [{**terminal, "connected": False}],
                         [{**terminal, "orphaned": True}], [{**terminal, "connected": None}],
                         [{**terminal, "title": "ordinary shell"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "非桥接"):
                    verify(rows)
            with self.assertRaisesRegex(ValueError, "非桥接"):
                weixin.verify_message("msg_new", "home", lambda: [mail], lambda: None)
            self.assertEqual(weixin.target("bot@im.bot", "owner@im.wechat"), ("weixin", "owner@im.wechat"))
            for owner in (None, "stranger@im.wechat"):
                (home / "pending-reqs.json").write_text(json.dumps({"msg_new": {"fromUserId": owner}}))
                with self.assertRaisesRegex(ValueError, "发送人"):
                    verify([terminal])

    def test_weixin_push_uses_system_ca_and_preserves_explicit_bundle(self):
        with self.weixin_state() as home, patch.object(weixin, "cli_path", return_value=Path("/plugin/cli")), \
                patch.object(weixin.shutil, "which", return_value="/bin/node"), \
                patch.object(weixin.subprocess, "run") as run:
            (home / "config.json").unlink()
            ca = home / "system.pem"
            ca.touch()
            with patch.object(weixin, "SYSTEM_CA", ca), patch.dict(os.environ, NODE_TLS_REJECT_UNAUTHORIZED="0"):
                with patch.dict(os.environ, NODE_EXTRA_CA_CERTS=""):
                    weixin.push("owner@im.wechat", "回执")
                    self.assertEqual(run.call_args.kwargs["env"]["NODE_EXTRA_CA_CERTS"], str(ca))
                with patch.dict(os.environ, NODE_EXTRA_CA_CERTS="/custom.pem"):
                    weixin.push("owner@im.wechat", "回执")
                    self.assertEqual(run.call_args.kwargs["env"]["NODE_EXTRA_CA_CERTS"], "/custom.pem")
                self.assertNotIn("NODE_TLS_REJECT_UNAUTHORIZED", run.call_args.kwargs["env"])
                self.assertEqual(run.call_args.kwargs["env"]["ORCA_WEIXIN_STATE_DIR"], str(home.resolve()))
                self.assertNotIn("--req", run.call_args.args[0])
                run.side_effect = subprocess.CalledProcessError(1, ["secret"], stderr="secret")
                with self.assertRaisesRegex(ValueError, "^微信插件推送失败或结果未确认$"):
                    weixin.push("owner@im.wechat", "回执")

    def test_weixin_sync_uses_native_preferred_and_falls_back_only_when_unreachable(self):
        mail = {"id": "msg_new", "from_handle": "term_bridge", "type": "question",
                "to_handle": "orca_session_id:home", "subject": "微信: 进度"}
        with self.weixin_state():
            for online, accepted, route, status in ((True, True, "orca", "queued"),
                                                    (True, False, "push", "sent"),
                                                    (False, False, "push", "sent")):
                receipts = self.path.parent / f"receipts-{online}-{accepted}"
                with self.subTest(online=online, accepted=accepted), patch.object(weixin, "RECEIPTS", receipts), \
                        patch.object(weixin, "push") as push, \
                        patch.object(feishu, "weixin_reply_orca", return_value=accepted) as native:
                    terminals = lambda: [{"handle": "term_bridge", "connected": online}]
                    args = ("msg_new", "home", "回执", lambda: [mail], terminals, native)
                    sent = weixin.reply_message(*args)
                    self.assertEqual((sent["route"], sent["reply_status"]), (route, status))
                    self.assertTrue(weixin.reply_message(*args)["duplicate"])
                    self.assertEqual(native.call_count, int(online))
                    self.assertEqual(push.call_count, int(route == "push"))
                    self.assertEqual(weixin.read_state("delivered-reqs.json", {}), {"msg_done": 1})

    def test_weixin_sync_blocks_existing_concurrent_and_uncertain_replies(self):
        mail = {"id": "msg_new", "from_handle": "term_bridge", "type": "question",
                "to_handle": "orca_session_id:home", "subject": "微信: 进度"}
        terminals = lambda: [{"handle": "term_bridge", "connected": True}]
        queued = {"thread_id": "msg_new", "type": "status", "body": "先前回执",
                  "from_handle": mail["to_handle"], "to_handle": mail["from_handle"]}
        with self.weixin_state(), patch.object(weixin, "push") as push, \
                patch.object(feishu, "weixin_reply_orca") as native:
            self.assertEqual(weixin.reply_message("msg_new", "home", "回执", lambda: [mail, queued],
                                                  terminals, native)["reply_status"], "queued")
            self.assertTrue(weixin.reply_message("msg_done", "home", "回执",
                                                 lambda: [{**mail, "id": "msg_done"}],
                                                 terminals, native)["duplicate"])
            with self.assertRaisesRegex(ValueError, "无法确认"):
                weixin.reply_message("msg_new", "home", "回执", lambda: [mail], lambda: None, native)
            self.assertFalse(weixin.RECEIPTS.exists())
            native.assert_not_called()
            args = ("msg_new", "home", "回执", lambda: [mail], terminals, native)

            def native_with_overlap(*_):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with self.assertRaisesRegex(ValueError, "结果未确认"):
                        pool.submit(weixin.reply_message, *args).result()
                raise ValueError("原生回执超时")

            native.side_effect = native_with_overlap
            with self.assertRaisesRegex(ValueError, "原生回执超时"):
                weixin.reply_message(*args)
            with self.assertRaisesRegex(ValueError, "结果未确认"):
                weixin.reply_message(*args)
            native.assert_called_once()
            push.assert_not_called()

    def test_weixin_sync_rechecks_orca_inbox_before_fallback(self):
        mail = {"id": "msg_new", "from_handle": "term_rotated", "type": "question",
                "to_handle": "orca_session_id:home", "subject": "微信: 进度"}
        queued = {"thread_id": "msg_new", "type": "status", "body": "已应答",
                  "from_handle": mail["to_handle"], "to_handle": mail["from_handle"]}
        snapshots = iter(([mail], [queued, mail]))
        terminals = lambda: [{"handle": "term_rotated", "connected": True, "title": "WeChat Bridge"}]
        with self.weixin_state(), patch.object(weixin, "push") as push:
            report = weixin.reply_message("msg_new", "home", "回执", lambda: next(snapshots),
                                          terminals, lambda *_: False)
            self.assertEqual((report["bridge_source"], report["reply_status"], report["duplicate"]),
                             ("auto", "queued", True))
            push.assert_not_called()

    def test_weixin_sync_uncertain_push_is_not_resent_or_marked_delivered(self):
        mail = {"id": "msg_new", "from_handle": "term_bridge", "type": "question",
                "to_handle": "orca_session_id:home", "subject": "微信: 进度"}
        with self.weixin_state(), patch.object(weixin, "push", side_effect=ValueError("推送超时")) as push:
            args = ("msg_new", "home", "回执", lambda: [mail], lambda: [], None)
            with self.assertRaisesRegex(ValueError, "推送超时"):
                weixin.reply_message(*args)
            with self.assertRaisesRegex(ValueError, "结果未确认"):
                weixin.reply_message(*args)
            push.assert_called_once()
            self.assertIn("msg_new", weixin.read_state("pending-reqs.json", {}))
            self.assertNotIn("msg_new", weixin.read_state("delivered-reqs.json", {}))

    def test_weixin_orca_reply_requires_structured_terminal_not_found_for_fallback(self):
        missing = {"ok": False, "error": {"code": "terminal_not_found", "data": {"effectsApplied": False}}}
        with patch.object(feishu.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, json.dumps(missing), "")
            self.assertFalse(feishu.weixin_reply_orca("msg_new", "回执"))
            self.assertEqual(run.call_args.kwargs["input"], "回执")
            run.return_value = subprocess.CompletedProcess([], 0, '{"ok":true}', "")
            self.assertTrue(feishu.weixin_reply_orca("msg_new", "回执"))
            for stdout in ('terminal_not_found', '{"ok":false,"error":{"code":"runtime_unavailable"}}',
                           '{"ok":false,"error":{"code":"terminal_not_found","data":{"effectsApplied":true}}}'):
                run.return_value = subprocess.CompletedProcess([], 1, stdout, "")
                with self.assertRaisesRegex(ValueError, "结果未确认"):
                    feishu.weixin_reply_orca("msg_new", "回执")

    def test_intake_routes_only_verified_related_messages_in_same_scope(self):
        for source in ("feishu", "weixin"):
            scope = (source, "tenant", "chat")
            ref = {"source": source, "tenant": "tenant", "chat": "chat", "verified": True,
                   "message": "next", "related_messages": ["first"]}
            run = "run_aaaaaaaaaaaa" if source == "feishu" else "run_bbbbbbbbbbbb"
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

    def test_weixin_uses_verified_bridge_reference_not_message_body(self):
        mail = {"id": "msg_new", "type": "question", "from_handle": "term_bridge",
                "subject": "微信: 继续", "body": "msg_forged", "to_handle": "orca_session_id:isolated"}
        with self.weixin_state() as home:
            pending = {"msg_new": {"fromUserId": "owner@im.wechat", "previous": "msg_first"}}
            (home / "pending-reqs.json").write_text(json.dumps(pending))
            result = weixin.verify_message("msg_new", "isolated", lambda: [mail])
            self.assertEqual(result["related_messages"], ["msg_first"])
            with self.assertRaises(ValueError):
                weixin.verify_message("msg_new", "home", lambda: [mail])

    def test_routes_follow_claim_source_and_notify_once_per_channel(self):
        weixin_run, feishu_run = "run_aaaaaaaaaaaa", "run_bbbbbbbbbbbb"
        with state.connect(self.path) as db:
            for key, run in ((("weixin", "bot@im.bot", "owner@im.wechat", "msg_new"), weixin_run),
                             (("feishu", "tenant", "oc_Test", "om_Test"), feishu_run)):
                state.bind_event(db, key, state.claim_event(db, key)["token"], run)
                self.assertEqual(state.claim_event(db, key), {"claimed": False, "run_id": run})
            self.assertEqual([r["source"] for r in state.claim_routes(db, weixin_run)], ["weixin"])
            self.assertNotIn("token", state.claim_routes(db, feishu_run)[0])
        lark, pushed = [], []

        def native(command, *args, **kwargs):
            if command == ("lark-cli",):
                lark.append(args)
                return {"ok": True}
            if args[:2] == ("orchestration", "gate-list"):
                run = args[3]
                return {"result": {"runId": run, "gates": [{"id": "gate_x", "status": "pending"}]}}
            return {"result": {}}

        with self.weixin_state(), patch.object(feishu, "native_json", side_effect=native), \
                patch.object(weixin, "push", side_effect=lambda chat, text: pushed.append(chat)):
            self.assertEqual(feishu.notify_approvals(self.path, "")["sent"], 2)
            self.assertEqual(feishu.notify_approvals(self.path, "")["sent"], 0)
        self.assertEqual(pushed, ["owner@im.wechat"])
        self.assertEqual([call[:4] for call in lark], [("im", "+messages-reply", "--message-id", "om_Test")])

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
