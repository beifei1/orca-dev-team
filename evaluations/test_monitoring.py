"""验证 Orca 巡检范围、告警去重、超时与用量证据。

作者：wangzhichao
创建日期：2026-12-08
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from harness_state import SCHEMA
from monitoring import UNKNOWN, load_settings, scan


class MonitoringTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state #1.sqlite"
        self.alerts = self.root / "alerts.sqlite"
        with closing(sqlite3.connect(self.state)) as connection:
            connection.executescript(SCHEMA)
        self.replies = {}
        self.calls = []
        self.settings = {**load_settings(None), "native_unknown_timeout_seconds": 10,
                         "reservation_timeout_seconds": 10, "human_wait_timeout_seconds": 20}

    def add(self, task_id="task_1", run_id="run_1", dispatch_id="ctx_1", state="started", retry_of="", at=100):
        with closing(sqlite3.connect(self.state)) as connection, connection:
            connection.execute(
                """INSERT INTO dispatches (run_id, task_id, retry_of, project, role, state, command, previous,
                   request_id, dispatch_id, owner_pid, created_at, updated_at)
                   VALUES (?, ?, ?, 'project', 'Executor', ?, '[]', '{}', ?, ?, 0, ?, ?)""",
                (run_id, task_id, retry_of, state, f"req_{task_id}_{retry_of}", dispatch_id, at, at),
            )

    def read(self, operation, selector, value):
        self.calls.append((operation, selector, value))
        return self.replies.get(value, ({}, "runtime_access_denied"))

    def observe(self, now, run_id=None):
        return scan(self.state, self.alerts, run_id, self.settings, self.read, now)

    def native(self, task_id="task_1", dispatch_id="ctx_1", run_id="run_1", status="dispatched", liveness="alive"):
        native = {
            "dispatch": {"id": dispatch_id, "taskId": task_id, "runId": run_id, "status": status, "dispatchedAt": 100},
            "worker": {"state": "running", "progressNote": "private transcript text"},
            "projection": {"liveness": {"verdict": liveness}},
            "observation": {"agentWait": None},
        }
        self.replies[dispatch_id] = (native, None)
        return native

    def test_scope_and_read_only_metadata(self):
        self.add()
        self.add(task_id="task_2", run_id="run_2", dispatch_id="ctx_2")
        self.native()
        before = self.state.read_bytes()
        report = self.observe(101, "run_1")

        self.assertEqual(self.calls, [("worker-show", "--dispatch", "ctx_1")])
        self.assertEqual(report["status"], "OK")
        self.assertEqual(report["runs"][0]["usage"]["total_tokens"], UNKNOWN)
        self.assertEqual(report["runs"][0]["usage"]["billed_cost"], UNKNOWN)
        self.assertNotIn("private transcript text", json.dumps(report))
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(self.observe(102, "run_not_registered")["reason"], "run_not_tracked")

    def test_unavailable_alert_dedupes_and_recurs_after_recovery(self):
        self.add()

        self.assertEqual(self.observe(101)["status"], UNKNOWN)
        first = self.observe(111)
        self.assertEqual([alert["code"] for alert in first["new_alerts"]], ["native_unavailable"])
        self.assertEqual(first["new_alerts"][0]["detail"], "runtime_access_denied")
        repeat = self.observe(112)
        self.assertEqual(repeat["active_alerts"], 1)
        self.assertEqual(repeat["new_alerts"], [])

        self.native()
        self.assertEqual(self.observe(113)["active_alerts"], 0)
        self.replies.clear()
        self.observe(114)
        recurring = self.observe(124)["new_alerts"]
        self.assertEqual(len(recurring), 1)
        self.assertNotEqual(recurring[0]["id"], first["new_alerts"][0]["id"])

    def test_unavailable_identity_attribution_stays_unknown(self):
        self.add()
        self.native(run_id="other_run", liveness="exited")["usage"] = {
            "scope": "dispatch", "dispatchId": "ctx_1", "cumulative": True, "totalTokens": 999,
        }
        report = self.observe(101)
        worker = report["runs"][0]["dispatches"][0]
        self.assertEqual(worker["native_error"], "native_identity_mismatch")
        self.assertEqual(worker["usage"]["total_tokens"], UNKNOWN)
        self.assertEqual(worker["liveness"], UNKNOWN)

    def test_request_observations_keep_distinct_attempts(self):
        self.add(dispatch_id=None, state="unknown")
        self.add(dispatch_id=None, state="reserved", retry_of="ctx_older")
        self.replies["req_task_1_"] = ({"requestId": "req_task_1_", "state": "absent"}, None)
        report = self.observe(110)

        self.assertEqual(len(report["new_alerts"]), 2)
        self.assertEqual({alert["code"] for alert in report["new_alerts"]}, {"launch_receipt_missing"})
        self.assertEqual(report["runs"][0]["usage"]["dispatches"], 2)
        self.assertEqual(report["runs"][0]["dispatches"][0]["request_status"], "absent")
        self.assertEqual(self.observe(111)["new_alerts"], [])

    def test_wait_age_needs_proof_and_suppresses_work_timeout(self):
        self.add()
        native = self.native()
        native["observation"]["agentWait"] = {"kind": "permission", "title": "private prompt"}
        self.settings["heartbeat_timeout_seconds"] = 10
        self.settings["worker_timeout_seconds"] = 10
        native["dispatch"]["lastHeartbeatAt"] = 100

        self.assertEqual(self.observe(111)["new_alerts"], [])
        report = self.observe(131)
        self.assertEqual([alert["code"] for alert in report["new_alerts"]], ["human_wait_timeout"])
        self.assertNotIn("private prompt", json.dumps(report))

        native["observation"]["agentWait"] = None
        report = self.observe(132)
        self.assertEqual({alert["code"] for alert in report["new_alerts"]}, {"heartbeat_timeout", "worker_timeout"})
        self.assertEqual(report["active_alerts"], 2)

    def test_unverifiable_liveness_and_settled_worker(self):
        self.add()
        native = self.native(liveness="unverifiable")
        native["observation"] = {}
        self.assertEqual(self.observe(101)["runs"][0]["dispatches"][0]["human_wait"], UNKNOWN)
        report = self.observe(111)
        self.assertEqual([alert["code"] for alert in report["new_alerts"]], ["liveness_unknown"])
        native["dispatch"]["status"] = "completed"
        native["projection"]["liveness"]["verdict"] = "exited"
        report = self.observe(112)
        self.assertEqual(report["status"], "OK")
        self.assertEqual(report["active_alerts"], 0)

    def test_verified_native_usage_thresholds_and_partial_totals(self):
        self.add()
        self.add(task_id="task_2", dispatch_id="ctx_2")
        one = self.native()
        two = self.native(task_id="task_2", dispatch_id="ctx_2")
        one["usage"] = {"dispatchId": "ctx_1", "cumulative": True, "scope": "dispatch", "totalTokens": 102,
                        "billedCost": {"currency": "USD", "amount": "2.01"}}
        two["usage"] = {"dispatchId": "ctx_2", "cumulative": True, "scope": "session", "totalTokens": 99}
        self.settings["run_token_limit"] = 100
        config = self.root / "configuration.json"
        config.write_text('{"run_cost_limits":{"USD":"2.00"}}', encoding="utf-8")
        self.settings["run_cost_limits"] = load_settings(config)["run_cost_limits"]

        partial = self.observe(101)
        self.assertEqual({alert["code"] for alert in partial["new_alerts"]},
                         {"token_limit_reached", "cost_limit_reached_USD"})
        usage = partial["runs"][0]["usage"]
        self.assertEqual(usage["known_token_subtotal"], 102)
        self.assertEqual(usage["total_tokens"], UNKNOWN)
        self.assertEqual(usage["known_cost_subtotals"], {"USD": "2.01"})
        self.assertEqual(usage["billed_cost"], UNKNOWN)

        two["usage"].update(scope="dispatch", totalTokens=0, billedCost={"currency": "CNY", "amount": "0.00"})
        complete = self.observe(102)
        usage = complete["runs"][0]["usage"]
        self.assertEqual(usage["total_tokens"], 102)
        self.assertEqual(usage["billed_cost"], {"CNY": "0.00", "USD": "2.01"})
        self.assertEqual(complete["new_alerts"], [])
        self.settings["run_cost_limits"] = {}
        disabled = self.observe(103)
        self.assertEqual(disabled["active_alerts"], 1)
        self.assertEqual(disabled["new_alerts"], [])

    def test_concurrent_scans_emit_once(self):
        self.add()
        self.observe(101)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.observe, [111] * 4))
        self.assertEqual(sum(len(report["new_alerts"]) for report in results), 1)
        with closing(sqlite3.connect(self.alerts)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM monitoring_alerts").fetchone()[0], 1)

    def test_cli_defaults_to_local_and_normalizes_orca_failure(self):
        self.add()
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "monitoring.py"), "--state", str(self.state), "--alerts", str(self.alerts),
             "--orca", str(self.root / "nonexistent-orca")], check=True, capture_output=True, text=True,
        )
        report = json.loads(completed.stdout)
        self.assertEqual(report["scope"], "all")
        self.assertEqual(report["status"], UNKNOWN)
        self.assertEqual(report["runs"][0]["dispatches"][0]["native_error"], "orca_unavailable")


if __name__ == "__main__":
    unittest.main()
