"""定期核对已登记派单、保存去重告警；知识库由独立 Bot 维护。

作者：wangzhichao
创建日期：2026-12-08
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from harness import orca_command, reconcile
from harness_state import DEFAULT_STATE, active_attempts, connect, read_state
from monitoring import load_settings, orca_reader, scan


SCRIPTS = Path(__file__).resolve().parent


def print_report(report, stream=None):
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(json.dumps({"observed_at": timestamp, **report}, ensure_ascii=False), file=stream, flush=True)


def has_monitoring_work(state_path):
    if state_path.exists():
        with read_state(state_path) as db:
            if active_attempts(db):
                return True
    alerts = state_path.parent / "alerts.sqlite3"
    if not alerts.exists():
        return False
    with closing(sqlite3.connect(f"{alerts.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        return db.execute(
            "SELECT 1 FROM monitoring_conditions WHERE state_file = ? AND alert_id IS NOT NULL LIMIT 1",
            (str(state_path.resolve()),),
        ).fetchone() is not None


def cycle(state_path):
    orca = orca_command()
    pending = []
    with connect(state_path) as db:
        for row in active_attempts(db):
            try:
                reconcile(db, orca, row)
            except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.TimeoutExpired) as error:
                pending.append({"run_id": row["run_id"], "task_id": row["task_id"], "detail": str(error)})
    config = SCRIPTS.parent / "policies" / "monitoring.json"
    settings = load_settings(config if config.exists() else None)
    read = orca_reader(orca[0], settings["orca_timeout_seconds"],
                       time.monotonic() + settings["scan_timeout_seconds"])
    report = scan(state_path, state_path.parent / "alerts.sqlite3", None, settings, read, int(time.time()))
    return {"monitoring": report["status"], "new_alerts": report["new_alerts"],
            "active_alerts": report["active_alerts"], "reconcile_errors": pending}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-qmd", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--scheduled", action="store_true", help="定时运行时先检查是否有待处理派单或告警")
    args = parser.parse_args()
    try:
        DEFAULT_STATE.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        lock = os.open(DEFAULT_STATE.parent / "maintenance.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print_report({"status": "busy"})
                return 0
            if args.scheduled and not has_monitoring_work(DEFAULT_STATE):
                return 0
            report = cycle(DEFAULT_STATE)
        finally:
            os.close(lock)
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print_report({"status": "error", "detail": str(exc)}, sys.stderr)
        return 1
    print_report(report)
    return 1 if report["reconcile_errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
