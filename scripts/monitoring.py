"""只读巡检本地受管 Orca 派单，汇总可核实的用量并持久化告警。

作者：wangzhichao
创建日期：2026-12-08
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from harness_state import read_state


UNKNOWN = "UNKNOWN"
CLOSED = {"settled", "refused"}
NATIVE_CLOSED = {"completed", "failed", "cancelled", "canceled", "abandoned", "revoked"}
LIVENESS = {"alive", "exited", "lost", "unverifiable"}
INTEGER_SETTINGS = {
    "reservation_timeout_seconds": 300,
    "native_unknown_timeout_seconds": 300,
    "heartbeat_timeout_seconds": 900,
    "worker_timeout_seconds": 7200,
    "human_wait_timeout_seconds": 900,
    "orca_timeout_seconds": 10,
    "scan_timeout_seconds": 90,
}


@dataclass(frozen=True)
class Condition:
    active: bool
    delay: int = 0
    evidence_since: int | None = None
    detail: str | None = None


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def code(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) else UNKNOWN


def nonnegative_decimal(value):
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        return None
    if isinstance(value, str) and not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,12})?", value):
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        return None
    if not parsed.is_finite() or parsed < 0 or parsed >= 10**16 or parsed.as_tuple().exponent < -12:
        return None
    return parsed


def currency_code(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) is not None


def load_settings(path):
    overrides = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal) if path else {}
    expected = {*INTEGER_SETTINGS, "run_token_limit", "run_cost_limits"}
    if not isinstance(overrides, dict) or overrides.keys() - expected:
        raise ValueError("invalid monitoring configuration keys")
    settings = {**INTEGER_SETTINGS, "run_token_limit": None, "run_cost_limits": {}, **overrides}
    for key in INTEGER_SETTINGS:
        if type(settings[key]) is not int or settings[key] <= 0:
            raise ValueError(f"{key} must be a positive integer")
    token_limit = settings["run_token_limit"]
    if token_limit is not None and (type(token_limit) is not int or token_limit <= 0):
        raise ValueError("run_token_limit must be null or a positive integer")
    costs = settings["run_cost_limits"]
    if not isinstance(costs, dict):
        raise ValueError("run_cost_limits must map currency codes to positive amounts")
    parsed_costs = {currency: nonnegative_decimal(value) for currency, value in costs.items()}
    if any(not currency_code(currency) or not amount for currency, amount in parsed_costs.items()):
        raise ValueError("run_cost_limits must map currency codes to positive amounts")
    settings["run_cost_limits"] = parsed_costs
    return settings


def tracked_dispatches(path, run_id):
    with read_state(path) as connection:
        query = """SELECT run_id, task_id, retry_of, project, state, request_id, dispatch_id, created_at, updated_at
                   FROM dispatches WHERE (? IS NULL OR run_id = ?)
                   ORDER BY (state IN ('settled', 'refused')), updated_at DESC, run_id, task_id, retry_of"""
        return list(connection.execute(query, (run_id, run_id)))


def orca_reader(executable, timeout, deadline):
    def read(operation, selector, value):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {}, "scan_timeout"
        argv = [executable, "orchestration", operation, "--environment", "local", selector, value, "--full", "--json"]
        try:
            process = subprocess.run(argv, capture_output=True, encoding="utf-8", timeout=min(timeout, remaining))
            receipt = json.loads(process.stdout, parse_float=Decimal)
        except subprocess.TimeoutExpired:
            return {}, "orca_timeout"
        except OSError:
            return {}, "orca_unavailable"
        except (ValueError, UnicodeError):
            return {}, "invalid_native_response"
        receipt = object_or_empty(receipt)
        if process.returncode == 0 and receipt.get("ok") is True and isinstance(receipt.get("result"), dict):
            return receipt["result"], None
        return {}, code(object_or_empty(receipt.get("error")).get("code"))

    return read


def native_time(value, now):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            # Orca also returns SQLite's UTC timestamp format for durable records.
            if stamp.tzinfo is None:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
                    return None
                stamp = stamp.replace(tzinfo=timezone.utc)
            seconds = int(stamp.timestamp())
        except (ValueError, OverflowError, OSError):
            return None
    elif type(value) is int:
        seconds = value // 1000 if value >= 100_000_000_000 else value
    else:
        return None
    return seconds if 0 < seconds <= now else None


def worker_usage(result, dispatch_id):
    # Only dispatch-attributed cumulative usage can be summed without double counting turns or sessions.
    usage = object_or_empty(result.get("usage"))
    if usage.get("dispatchId") != dispatch_id or usage.get("scope") != "dispatch" or usage.get("cumulative") is not True:
        return {"total_tokens": UNKNOWN, "cost": UNKNOWN, "source": UNKNOWN}
    tokens = usage.get("totalTokens")
    tokens = tokens if type(tokens) is int and tokens >= 0 else UNKNOWN
    billed = object_or_empty(usage.get("billedCost"))
    amount = nonnegative_decimal(billed.get("amount"))
    currency = billed.get("currency")
    cost = {"amount": format(amount, "f"), "currency": currency} if amount is not None and currency_code(currency) else UNKNOWN
    source = "orca_worker_show" if tokens != UNKNOWN or cost != UNKNOWN else UNKNOWN
    return {"total_tokens": tokens, "cost": cost, "source": source}


def inspect_dispatch(row, read, settings, now):
    run_id, task_id = row["run_id"], row["task_id"]
    launch_state = row["state"]
    dispatch_id = row["dispatch_id"]
    report = {key: row[key] for key in ("run_id", "task_id", "retry_of", "project", "request_id", "dispatch_id", "state")}
    report.update(native_status=UNKNOWN, worker_status=UNKNOWN, liveness=UNKNOWN, human_wait=UNKNOWN, progress_at=UNKNOWN,
                  request_status=UNKNOWN, usage=worker_usage({}, dispatch_id), native_error=None)
    conditions = {}
    if not dispatch_id and launch_state not in CLOSED and row["request_id"]:
        receipt, error = read("request-show", "--request", row["request_id"])
        if error:
            report["native_error"] = error
        elif receipt.get("requestId") != row["request_id"]:
            report["native_error"] = "native_identity_mismatch"
        else:
            report["request_status"] = code(receipt.get("state"))

    if not dispatch_id:
        delay = settings["reservation_timeout_seconds"]
        conditions["launch_receipt_missing"] = Condition(launch_state not in CLOSED, delay, row["updated_at"],
                                                        report["native_error"] or report["request_status"])
        return report, conditions

    result, error = read("worker-show", "--dispatch", dispatch_id)
    native = object_or_empty(result.get("dispatch"))
    if not error and (native.get("id"), native.get("runId"), native.get("taskId")) != (dispatch_id, run_id, task_id):
        error = "native_identity_mismatch"
    report["native_error"] = error
    conditions["launch_receipt_missing"] = Condition(False)
    is_open = launch_state not in CLOSED
    if error:
        conditions["native_unavailable"] = Condition(is_open, settings["native_unknown_timeout_seconds"], detail=error)
        return report, conditions

    projection = object_or_empty(result.get("projection"))
    liveness = code(object_or_empty(projection.get("liveness")).get("verdict"))
    observation = object_or_empty(result.get("observation"))
    if liveness not in LIVENESS:
        observed = code(observation.get("status"))
        liveness = observed if observed in LIVENESS else UNKNOWN
    native_status = code(native.get("status"))
    worker_status = code(object_or_empty(result.get("worker")).get("state"))
    wait = observation.get("agentWait", UNKNOWN)
    waiting = True if isinstance(wait, dict) and wait else False if wait is None else UNKNOWN
    progress = [native_time(native.get(key), now) for key in ("lastHeartbeatAt", "progressUpdatedAt")]
    progress_at = max((stamp for stamp in progress if stamp is not None), default=None)
    started_at = native_time(native.get("dispatchedAt"), now) or row["created_at"]
    report.update(native_status=native_status, worker_status=worker_status, liveness=liveness, human_wait=waiting,
                  progress_at=progress_at if progress_at is not None else UNKNOWN, usage=worker_usage(result, dispatch_id))

    is_open = is_open and native_status not in NATIVE_CLOSED
    conditions["native_unavailable"] = Condition(False)
    conditions["native_status_unknown"] = Condition(is_open and native_status == UNKNOWN,
                                                    settings["native_unknown_timeout_seconds"])
    conditions["worker_failed"] = Condition(launch_state != "refused" and native_status == "failed")
    for key in ("liveness_unknown", "worker_lost", "worker_exited", "heartbeat_timeout", "worker_timeout", "human_wait_timeout"):
        if not is_open:
            conditions[key] = Condition(False)
    if is_open:
        conditions["liveness_unknown"] = Condition(liveness in {UNKNOWN, "unverifiable"},
                                                    settings["native_unknown_timeout_seconds"], detail=liveness)
        conditions["worker_lost"] = Condition(liveness == "lost")
        conditions["worker_exited"] = Condition(liveness == "exited")
        if waiting is not True:
            conditions["worker_timeout"] = Condition(True, settings["worker_timeout_seconds"], started_at)
            if progress_at is not None:
                conditions["heartbeat_timeout"] = Condition(True, settings["heartbeat_timeout_seconds"], progress_at)
        else:
            conditions["worker_timeout"] = Condition(False)
            conditions["heartbeat_timeout"] = Condition(False)
        if waiting != UNKNOWN:
            since = native_time(object_or_empty(wait).get("since"), now)
            conditions["human_wait_timeout"] = Condition(waiting, settings["human_wait_timeout_seconds"], since)
    return report, conditions


def aggregate_usage(rows, settings):
    # Refused reservations have no worker and therefore do not affect coverage.
    workers = [row for row in rows if row["state"] != "refused"]
    unique = {row["dispatch_id"] or (row["task_id"], row["retry_of"]): row["usage"] for row in workers}
    usages = list(unique.values())
    known_tokens = [usage["total_tokens"] for usage in usages if usage["total_tokens"] != UNKNOWN]
    known_costs = defaultdict(list)
    for usage in usages:
        if usage["cost"] != UNKNOWN:
            cost = usage["cost"]
            known_costs[cost["currency"]].append(Decimal(cost["amount"]))
    token_complete = bool(usages) and len(known_tokens) == len(usages)
    cost_count = sum(len(values) for values in known_costs.values())
    cost_complete = bool(usages) and cost_count == len(usages)
    token_subtotal = sum(known_tokens) if known_tokens else UNKNOWN
    with localcontext() as context:
        context.prec = 48
        totals = {currency: sum(values) for currency, values in known_costs.items()}
    cost_subtotals = {currency: format(amount, "f") for currency, amount in sorted(totals.items())}
    report = {"dispatches": len(usages), "reported_token_dispatches": len(known_tokens),
              "reported_cost_dispatches": cost_count, "total_tokens": token_subtotal if token_complete else UNKNOWN,
              "known_token_subtotal": token_subtotal, "billed_cost": cost_subtotals if cost_complete else UNKNOWN,
              "known_cost_subtotals": cost_subtotals if totals else UNKNOWN}
    conditions = {}
    token_limit = settings["run_token_limit"]
    if token_limit is None or token_complete or (known_tokens and token_subtotal >= token_limit):
        conditions["token_limit_reached"] = Condition(token_limit is not None and token_subtotal != UNKNOWN
                                                     and token_subtotal >= token_limit)
    for currency, limit in settings["run_cost_limits"].items():
        if cost_complete or (currency in totals and totals[currency] >= limit):
            conditions[f"cost_limit_reached_{currency}"] = Condition(totals.get(currency, Decimal(0)) >= limit)
    return report, conditions


def record_alerts(path, state_file, run_scope, observations, cost_currencies, now):
    schema = """
        CREATE TABLE IF NOT EXISTS monitoring_conditions (
            state_file TEXT NOT NULL, run_id TEXT NOT NULL, task_id TEXT NOT NULL, retry_of TEXT NOT NULL,
            code TEXT NOT NULL, first_seen INTEGER, last_seen INTEGER NOT NULL, alert_id INTEGER,
            PRIMARY KEY (state_file, run_id, task_id, retry_of, code)
        );
        CREATE TABLE IF NOT EXISTS monitoring_alerts (
            id INTEGER PRIMARY KEY, state_file TEXT NOT NULL, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
            retry_of TEXT NOT NULL, request_id TEXT, code TEXT NOT NULL, first_seen INTEGER NOT NULL, created_at INTEGER NOT NULL,
            detail TEXT
        );
    """
    new_alerts = []
    state_key = str(state_file.resolve())
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(descriptor)
    with closing(sqlite3.connect(path, timeout=15)) as connection, connection:
        connection.executescript(schema)
        connection.execute("BEGIN IMMEDIATE")
        cost_alerts = connection.execute(
            """SELECT run_id, code FROM monitoring_conditions
               WHERE state_file = ? AND (? IS NULL OR run_id = ?) AND task_id = '' AND retry_of = ''
                 AND code GLOB 'cost_limit_reached_*' AND first_seen IS NOT NULL AND last_seen <= ?""",
            (state_key, run_scope, run_scope, now),
        ).fetchall()
        disabled = [(now, state_key, run_id, name) for run_id, name in cost_alerts
                    if name.removeprefix("cost_limit_reached_") not in cost_currencies]
        connection.executemany(
            """UPDATE monitoring_conditions SET first_seen = NULL, last_seen = ?, alert_id = NULL
               WHERE state_file = ? AND run_id = ? AND task_id = '' AND retry_of = '' AND code = ?""",
            disabled,
        )
        for (run_id, task_id, retry_of, request_id), conditions in observations:
            for name, condition in conditions.items():
                key = (state_key, run_id, task_id, retry_of, name)
                prior = connection.execute(
                    """SELECT first_seen, last_seen, alert_id FROM monitoring_conditions
                       WHERE (state_file, run_id, task_id, retry_of, code) = (?, ?, ?, ?, ?)""", key).fetchone()
                if prior is not None and prior[1] > now:
                    continue
                first_seen, alert_id = None, None
                if condition.active:
                    first_seen = condition.evidence_since
                    if first_seen is None:
                        first_seen = prior[0] if prior and prior[0] is not None else now
                    if prior and prior[0] is not None and first_seen <= prior[0]:
                        alert_id = prior[2]
                    if alert_id is None and now - first_seen >= condition.delay:
                        inserted = connection.execute(
                            """INSERT INTO monitoring_alerts
                               (state_file, run_id, task_id, retry_of, code, request_id, first_seen, created_at, detail)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (*key, request_id, first_seen, now, condition.detail))
                        alert_id = inserted.lastrowid
                        new_alerts.append({"id": alert_id, "run_id": run_id, "task_id": task_id or None,
                                           "request_id": request_id or None, "code": name, "first_seen": first_seen,
                                           "created_at": now, "detail": condition.detail})
                connection.execute(
                    """INSERT INTO monitoring_conditions VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (state_file, run_id, task_id, retry_of, code) DO UPDATE SET
                       first_seen = excluded.first_seen, last_seen = excluded.last_seen, alert_id = excluded.alert_id""",
                    (*key, first_seen, now, alert_id))
        active_count = connection.execute(
            """SELECT COUNT(*) FROM monitoring_conditions
               WHERE state_file = ? AND (? IS NULL OR run_id = ?) AND alert_id IS NOT NULL""",
            (state_key, run_scope, run_scope),
        ).fetchone()[0]
    return new_alerts, active_count


def scan(state_path, alerts_path, run_id, settings, read, now):
    if state_path.resolve() == alerts_path.resolve() or (alerts_path.exists() and state_path.samefile(alerts_path)):
        raise ValueError("launch state and alert database must be different files")
    rows = tracked_dispatches(state_path, run_id)
    if run_id and not rows:
        return {"status": UNKNOWN, "scope": run_id, "observed_at": now, "reason": "run_not_tracked",
                "tracked_runs": 0, "tracked_dispatches": 0, "unverified_dispatches": 0,
                "active_alerts": 0, "runs": [], "new_alerts": []}
    reports_by_run = defaultdict(list)
    observations = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for report, conditions in pool.map(lambda row: inspect_dispatch(row, read, settings, now), rows):
            key = (report["run_id"], report["task_id"], report["retry_of"], report["request_id"])
            reports_by_run[report["run_id"]].append(report)
            observations.append((key, conditions))
    runs = []
    for tracked_run, reports in sorted(reports_by_run.items()):
        usage, conditions = aggregate_usage(reports, settings)
        observations.append(((tracked_run, "", "", None), conditions))
        runs.append({"run_id": tracked_run, "launch_states": dict(Counter(row["state"] for row in reports)),
                     "usage": usage, "dispatches": reports})
    alerts, active_count = record_alerts(alerts_path, state_path, run_id, observations, settings["run_cost_limits"], now)
    tracked = [row for run in runs for row in run["dispatches"] if row["state"] not in CLOSED]
    incomplete = sum(row["native_status"] == UNKNOWN or
                     (row["native_status"] not in NATIVE_CLOSED and row["liveness"] in {UNKNOWN, "unverifiable", "lost"})
                     for row in tracked)
    status = "ALERT" if active_count else UNKNOWN if incomplete else "OK"
    return {"status": status, "scope": run_id or "all", "observed_at": now, "tracked_runs": len(runs),
            "tracked_dispatches": len(rows), "unverified_dispatches": incomplete, "active_alerts": active_count,
            "runs": runs, "new_alerts": alerts}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", type=Path, required=True, help="本地派单 SQLite 数据库")
    parser.add_argument("--alerts", type=Path, required=True, help="独立的告警 SQLite 数据库")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--run", help="仅巡检已登记的 Run")
    scope.add_argument("--all", action="store_true", help="巡检全部已登记的 Run（默认）")
    parser.add_argument("--config", type=Path, help="阈值 JSON 配置")
    parser.add_argument("--orca", default=os.environ.get("ORCA_CLI_COMMAND") or ("orca-ide" if sys.platform.startswith("linux") else "orca"))
    args = parser.parse_args()
    try:
        settings = load_settings(args.config)
        read = orca_reader(args.orca, settings["orca_timeout_seconds"], time.monotonic() + settings["scan_timeout_seconds"])
        report = scan(args.state, args.alerts, args.run, settings, read, int(time.time()))
    except (OSError, ValueError, sqlite3.Error) as error:
        if isinstance(error, OSError):
            detail = type(error).__name__
        else:
            detail = str(error)
        print(json.dumps({"status": "ERROR", "detail": detail}, ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
