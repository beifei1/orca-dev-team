"""持久化入站认领、审批绑定、派单请求、仓库写锁与启动预算。

作者：wangzhichao
创建日期：2026-12-08
"""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT / ".harness" / "state.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS dispatches (
    run_id TEXT NOT NULL, task_id TEXT NOT NULL, retry_of TEXT NOT NULL,
    project TEXT NOT NULL, role TEXT NOT NULL, state TEXT NOT NULL
      CHECK(state IN ('reserved', 'started', 'unknown', 'settled', 'refused')),
    command TEXT NOT NULL, previous TEXT NOT NULL, request_id TEXT, dispatch_id TEXT UNIQUE,
    owner_pid INTEGER NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    PRIMARY KEY(run_id, task_id, retry_of)
);
CREATE INDEX IF NOT EXISTS launch_budget ON dispatches(created_at, project);
CREATE TABLE IF NOT EXISTS repo_locks (
    repo_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL, retry_of TEXT NOT NULL,
    FOREIGN KEY(run_id, task_id, retry_of) REFERENCES dispatches(run_id, task_id, retry_of)
);
CREATE TABLE IF NOT EXISTS inbox_claims (
    source TEXT NOT NULL, tenant TEXT NOT NULL, chat TEXT NOT NULL, message TEXT NOT NULL,
    token TEXT NOT NULL, run_id TEXT, created_at INTEGER NOT NULL,
    PRIMARY KEY(source, tenant, chat, message)
);
CREATE TABLE IF NOT EXISTS approvals (
    action_id TEXT PRIMARY KEY, decision TEXT NOT NULL, actor TEXT NOT NULL,
    source TEXT NOT NULL, proof TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS approval_events (
    action_id TEXT NOT NULL REFERENCES approvals(action_id), decision TEXT NOT NULL,
    actor TEXT NOT NULL, source TEXT NOT NULL, proof TEXT NOT NULL, created_at INTEGER NOT NULL,
    UNIQUE(action_id, source, proof)
);
"""


def fingerprint(value):
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def approval_id(run_id, task_id, spec):
    repos = []
    for repo in sorted(spec["repositories"], key=lambda item: item["repo_id"]):
        repos.append({
            key: value.lower() if key.endswith("_sha") else value
            for key, value in repo.items()
        })
    return fingerprint({"run_id": run_id, "task_id": task_id, "spec": {
        **spec, "repositories": repos,
        "authorization": {**spec["authorization"], "scope": sorted(spec["authorization"]["scope"])},
    }})


@contextmanager
def connect(path):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=15)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = FULL")
        db.executescript(SCHEMA)
        yield db
    finally:
        db.close()


@contextmanager
def read_state(path):
    # WAL 读端可能需要创建辅助文件，查询连接仍禁止修改数据库内容。
    uri = f"{Path(path).resolve().as_uri()}?mode=rw"
    db = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        db.execute("PRAGMA query_only = ON")
        db.row_factory = sqlite3.Row
        yield db
    finally:
        db.close()


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def day_start(now, timezone):
    local = datetime.fromtimestamp(now, ZoneInfo(timezone))
    return int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def get_attempt(db, key):
    row = db.execute("SELECT * FROM dispatches WHERE run_id=? AND task_id=? AND retry_of=?", key).fetchone()
    return dict(row) if row else None


def active_attempts(db):
    return [dict(row) for row in db.execute(
        "SELECT * FROM dispatches WHERE state IN ('reserved', 'unknown', 'started') ORDER BY created_at"
    )]


def claim_event(db, key):
    with transaction(db):
        token = uuid4().hex
        cursor = db.execute(
            "INSERT INTO inbox_claims(source, tenant, chat, message, token, created_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(source, tenant, chat, message) DO NOTHING", (*key, token, int(time.time())),
        )
        if not cursor.rowcount:
            row = db.execute(
                "SELECT run_id FROM inbox_claims WHERE source=? AND tenant=? AND chat=? AND message=?", key,
            ).fetchone()
            return {"claimed": False, "run_id": row["run_id"]}
        return {"claimed": True, "token": token, "run_id": None}


def bind_event(db, key, token, run_id):
    with transaction(db):
        if db.execute(
            "SELECT 1 FROM inbox_claims WHERE run_id=? AND (source<>? OR tenant<>? OR chat<>?) LIMIT 1",
            (run_id, *key[:3]),
        ).fetchone():
            raise ValueError("Run 已绑定其他渠道、租户或会话，禁止混用回执目标")
        cursor = db.execute(
            "UPDATE inbox_claims SET run_id=? WHERE source=? AND tenant=? AND chat=? AND message=?"
            " AND token=? AND (run_id IS NULL OR run_id=?)", (run_id, *key, token, run_id),
        )
        if not cursor.rowcount:
            raise ValueError("入站认领令牌无效，或已绑定另外的 Run")
    return {"run_id": run_id, "bound": True}


def claim_routes(db, run_id):
    """只读返回 Run 绑定的入站来源和回复目标，不含认领令牌。"""
    return [dict(row) for row in db.execute(
        "SELECT source, tenant, chat, message, created_at FROM inbox_claims WHERE run_id=? ORDER BY created_at, rowid",
        (run_id,),
    )]


def record_approval(db, action, actor, source, proof, decision):
    with transaction(db):
        now = int(time.time())
        db.execute(
            "INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(action_id) DO NOTHING",
            (action, decision, actor, source, proof, now),
        )
        previous = db.execute(
            "SELECT decision, actor FROM approval_events WHERE action_id=? AND source=? AND proof=?",
            (action, source, proof),
        ).fetchone()
        if previous and (previous["decision"] != decision or previous["actor"] != actor):
            db.execute("UPDATE approvals SET decision='conflict' WHERE action_id=?", (action,))
        elif not previous:
            db.execute("INSERT INTO approval_events VALUES (?, ?, ?, ?, ?, ?)",
                       (action, decision, actor, source, proof, now))
        db.execute(
            "UPDATE approvals SET decision='conflict' WHERE action_id=? AND decision<>?", (action, decision),
        )
        status = db.execute("SELECT decision FROM approvals WHERE action_id=?", (action,)).fetchone()["decision"]
    return {"action_id": action, "decision": status}


def reserve(db, key, spec, command, previous, budgets, approval=None, *, approvers=None):
    now = int(time.time())
    project = spec["project"]
    repo_ids = (
        sorted({repo["repo_id"] for repo in spec.get("repositories", [])})
        if spec["role"] == "Executor" else []
    )
    with transaction(db):
        existing = get_attempt(db, key)
        if existing:
            raise ValueError(f"该派单已登记为 {existing['state']}，请核验原请求")
        if approval:
            row = db.execute("SELECT decision, actor, source FROM approvals WHERE action_id=?", (approval,)).fetchone()
            if not row or row["decision"] != "approved":
                raise ValueError(f"缺少同候选、目标分支与 HEAD 的有效审批：{approval}")
            if approvers is not None:
                events = db.execute(
                    "SELECT actor, source FROM approval_events WHERE action_id=? AND decision='approved'", (approval,)
                ).fetchall()
                if not any(event["actor"] in approvers.get(event["source"], ()) for event in [row, *events]):
                    raise ValueError("合并批准人未列入当前项目及审批来源白名单")
        start = day_start(now, budgets["timezone"])
        count, project_count = db.execute(
            "SELECT COUNT(*), COUNT(CASE WHEN project=? THEN 1 END) FROM dispatches WHERE created_at>=?",
            (project, start),
        ).fetchone()
        if count >= budgets["team_daily_launches"] or project_count >= budgets["project_daily_launches"]:
            raise ValueError("已达到当天的启动次数预算")
        for repo_id in repo_ids:
            lock = db.execute("SELECT run_id, task_id FROM repo_locks WHERE repo_id=?", (repo_id,)).fetchone()
            if lock:
                raise ValueError(f"仓库 {repo_id} 的写锁由 {lock['run_id']}/{lock['task_id']} 持有")
        db.execute(
            "INSERT INTO dispatches(run_id, task_id, retry_of, project, role, state, command, previous,"
            " owner_pid, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, ?)",
            (*key, project, spec["role"], json.dumps(command), json.dumps(previous), os.getpid(), now, now),
        )
        db.executemany("INSERT INTO repo_locks VALUES (?, ?, ?, ?)", [(repo, *key) for repo in repo_ids])


def update_attempt(db, key, state, request_id=None, dispatch_id=None, *, expected=None):
    with transaction(db):
        row = get_attempt(db, key)
        if row is None or (expected is not None and row["state"] != expected):
            raise ValueError("派单登记已变化，请重新核对原生状态")
        if row["state"] in {"settled", "refused"}:
            raise ValueError("派单已经结算")
        db.execute(
            "UPDATE dispatches SET state=?, request_id=COALESCE(?,request_id), dispatch_id=COALESCE(?,dispatch_id),"
            " owner_pid=?, updated_at=? WHERE run_id=? AND task_id=? AND retry_of=?",
            (state, request_id, dispatch_id, os.getpid(), int(time.time()), *key),
        )
        if state in {"settled", "refused"}:
            db.execute("DELETE FROM repo_locks WHERE run_id=? AND task_id=? AND retry_of=?", key)
    return get_attempt(db, key)
