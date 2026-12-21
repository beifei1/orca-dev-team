# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema==4.26.0"]
# ///
"""实现本地 Orca 派单准入、幂等请求恢复和研发入口认领。

作者：wangzhichao
创建日期：2026-12-08
"""

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from harness_state import (
    ROOT, DEFAULT_STATE, active_attempts, approval_id, bind_event, claim_event, claim_routes, connect,
    get_attempt, record_approval, reserve, update_attempt,
)
from permissions import assert_admission
from project_registry import read_registry
from validate import (InvalidData, check, check_compact_spec, check_new_spec, load_validators,
                      native_field, read_json, task_spec)


POLICY_PATH = ROOT / "policies" / "harness.json"
SETTLED = {"completed", "failed", "abandoned", "cancelled", "canceled"}


def require(condition, message):
    if not condition:
        raise InvalidData(message)


def read_policy():
    policy = read_json(POLICY_PATH)
    require(isinstance(policy["projects"], dict) and isinstance(policy["validation"], dict), "权限配置类型错误")
    require(type(policy.get("local_worker_dispatch_enabled")) is bool, "本机 Worker 派单开关须显式配置")
    registry = read_registry()
    for project_id, settings in policy["projects"].items():
        require(project_id in registry and isinstance(settings, dict) and settings.get("project") == project_id,
                f"权限配置中的项目未登记或不匹配：{project_id}")
        repo_ids = settings.get("repositories")
        require(isinstance(repo_ids, list) and all(isinstance(repo_id, str) for repo_id in repo_ids)
                and len(repo_ids) == len(set(repo_ids))
                and set(repo_ids) <= registry[project_id]["repositories"].keys(),
                f"权限白名单引用未登记或重复的 Repo UUID：{project_id}")
        approvers = settings.get("merge_approvers", {})
        require(isinstance(approvers, dict) and approvers.keys() <= {"orca", "feishu", "weixin"}
                and all(isinstance(actors, list) and all(isinstance(actor, str) and actor.strip() for actor in actors)
                        for actors in approvers.values()), f"合并批准人白名单无效：{project_id}")
    registered_ids = {repo_id for project in registry.values() for repo_id in project["repositories"]}
    require(policy["validation"].keys() <= registered_ids, "验证配置引用未登记的 Repo UUID")
    for repo_id, profile in policy["validation"].items():
        require(isinstance(profile, dict), f"验证配置类型错误：{repo_id}")
        if "allow_loopback" in profile:
            require(type(profile["allow_loopback"]) is bool, f"allow_loopback 必须为布尔值：{repo_id}")
        if "commands" in profile:
            commands = profile["commands"]
            require(isinstance(commands, list) and commands and all(
                isinstance(pair, dict) and set(pair) == {"build", "test"} and all(
                    isinstance(argv, list) and argv and all(isinstance(arg, str) and arg.strip() for arg in argv)
                    and Path(argv[0]).is_absolute() for argv in pair.values()) for pair in commands
            ), f"受信构建和测试命令配置无效：{repo_id}")
    for field in ("team_daily_launches", "project_daily_launches"):
        value = policy["budgets"][field]
        require(type(value) is int and value > 0, f"{field} 必须为正整数")
    return policy


def orca_command():
    return [os.environ.get("ORCA_CLI_COMMAND") or "orca", "--environment", "local"]


def orca_read(orca, *args):
    result = subprocess.run([*orca, *args, "--json"], capture_output=True, encoding="utf-8", timeout=30)
    label = "Orca " + " ".join(args[:2])
    require(result.returncode == 0, f"{label} 失败：{result.stderr.strip() or result.stdout.strip()}")
    envelope = json.loads(result.stdout)
    require(native_field(envelope, "ok", label) is True, f"{label} 返回失败")
    return native_field(envelope, "result", label)


def record_index(rows, label):
    indexed = {}
    require(isinstance(rows, list), f"{label} 必须是原生记录列表")
    for row in rows:
        key = native_field(row, "id", label)
        require(isinstance(key, str) and key and key not in indexed, f"{label} 包含空或重复 ID")
        indexed[key] = row
    return indexed


def task_rows(orca, run_id, *options):
    data = orca_read(orca, "orchestration", "task-list", "--run", run_id, "--full", *options)
    return record_index(native_field(data, "tasks", "Orca Task 列表"), "Orca Task")


def worker_ids(orca, run_id, task_id):
    options = ()
    seen_cursors = set()
    matches = []
    while True:
        data = orca_read(orca, "orchestration", "worker-list", "--run", run_id, "--limit", "100", "--full", *options)
        for worker in data["workers"]:
            if worker["taskId"] == task_id:
                require(worker["runId"] == run_id and worker["dispatchId"], "Worker 身份与 Run 不一致")
                matches.append(worker["dispatchId"])
        page = data["page"]
        cursor = page.get("nextCursor")
        if not page["hasMore"]:
            return list(dict.fromkeys(matches))
        require(isinstance(cursor, str) and cursor and cursor not in seen_cursors, "Orca Worker 分页游标无效")
        seen_cursors.add(cursor)
        options = ("--cursor", cursor)


def proof_of_exit(orca, key, dispatch_id):
    data = orca_read(orca, "orchestration", "worker-show", "--dispatch", dispatch_id, "--full")
    dispatch = data["dispatch"]
    require(dispatch["id"] == dispatch_id and dispatch["taskId"] == key[1] and dispatch["runId"] == key[0],
            "Worker 存活证据的身份与派单不符")
    projection = data.get("projection", {})
    liveness = projection.get("liveness", {})
    if dispatch["status"] not in SETTLED or liveness.get("verdict") != "exited":
        return False
    if liveness.get("source") != "resource_release":
        return data.get("observation", {}).get("exactWorker") is True
    resource = projection.get("resource", {})
    return (projection.get("dispatchId") == dispatch_id and projection.get("taskId") == key[1]
            and projection.get("runId") == key[0] and projection.get("evidence", {}).get("durable") is True
            and resource.get("ownerDispatchId") == dispatch_id and resource.get("state") == "released"
            and resource.get("releaseState") == "released" and resource.get("terminalState") == "released")


def process_is_gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def reconcile(db, orca, record):
    key = (record["run_id"], record["task_id"], record["retry_of"])
    state = record["state"]
    if state in {"settled", "refused"} or (state == "reserved" and not process_is_gone(record["owner_pid"])):
        return record
    dispatch_id = record["dispatch_id"]
    if not dispatch_id:
        found = set(worker_ids(orca, *key[:2])) - set(json.loads(record["previous"]))
        if len(found) != 1:
            if state == "reserved":
                return update_attempt(db, key, "unknown", expected=state)
            return record
        dispatch_id = found.pop()
    settled = proof_of_exit(orca, key, dispatch_id)
    if settled:
        return update_attempt(db, key, "settled", dispatch_id=dispatch_id, expected=state)
    if state != "started" or not record["dispatch_id"]:
        return update_attempt(db, key, "started", dispatch_id=dispatch_id, expected=state)
    return record


def ids_from_response(raw):
    try:
        envelope = json.loads(raw)
    except ValueError:
        return None, None
    if not isinstance(envelope, dict):
        return None, None
    result = envelope.get("result")
    result = result if isinstance(result, dict) else {}
    request = None
    dispatch = None
    nodes = [envelope, result]
    for field in ("error", "worker", "next", "recovery"):
        for node in (envelope.get(field), result.get(field)):
            if isinstance(node, dict):
                nodes.append(node)
    for node in nodes:
        request = request or node.get("retryRequestId") or node.get("requestId")
        dispatch = dispatch or node.get("dispatchId")
        argv = node.get("argv")
        if not request and isinstance(argv, list) and "--retry-request" in argv[:-1]:
            request = argv[argv.index("--retry-request") + 1]
    if dispatch is None and isinstance(result.get("dispatch"), dict):
        dispatch = result["dispatch"].get("id")
    return (
        request if isinstance(request, str) and request else None,
        dispatch if isinstance(dispatch, str) and dispatch.startswith("ctx_") else None,
    )


def send_launch(db, key, command):
    try:
        reply = subprocess.run(command, capture_output=True, encoding="utf-8")
    except (OSError, KeyboardInterrupt) as exc:
        update_attempt(db, key, "unknown", expected="reserved")
        print(f"启动结果未知，写锁保留：{exc}", file=sys.stderr)
        return 3
    if reply.stdout:
        print(reply.stdout, end="", flush=True)
    if reply.stderr:
        print(reply.stderr, end="", file=sys.stderr, flush=True)
    request, dispatch = ids_from_response(reply.stdout)
    confirmed = reply.returncode == 0 and dispatch is not None
    update_attempt(db, key, "started" if confirmed else "unknown", request, dispatch, expected="reserved")
    if not confirmed:
        print("启动未确认，写锁保留。先 reconcile 原 Task 与 Dispatch。", file=sys.stderr)
    return 0 if confirmed else 3


def get_target(orca, run_id, task_id, validator, *, ready):
    options = ("--ready",) if ready else ()
    task = task_rows(orca, run_id, *options).get(task_id)
    require(task is not None and task["run_id"] == run_id, f"目标 Task 未就绪或不在指定 Run：{task_id}")
    spec = task_spec(task)
    check(spec, validator, "原生 Task spec")
    check_compact_spec(spec)
    return spec


def project_policy(policy, project):
    value = policy["projects"].get(project)
    require(isinstance(value, dict), f"项目尚未纳入权限配置：{project}")
    return value


def require_local_dispatch(policy):
    require(policy.get("local_worker_dispatch_enabled") is True,
            "团队本机 Worker 派单已暂停，等待隔离执行端验证和放行")


def placement(orca, args, spec):
    repos = {repo["repo_id"]: repo for repo in spec.get("repositories", [])}
    if not repos and args.worktree_id == "current" and spec["role"] != "Executor":
        workspace = orca_read(orca, "worktree", "show", "--worktree", "current")["worktree"]
        require(Path(workspace["path"]).resolve() == ROOT, "无 Repo 的 Task 只能在团队配置目录启动")
        return ["--worktree", "current"], ()
    if args.new_repo:
        require(spec["task_type"] in {"implementation", "fix"} and len(repos) == 1
                and args.new_repo in repos and repos[args.new_repo].get("workspace_mode") == "new",
                "仅首次单仓写 Task 可创建任务 Worktree")
        return ["--worktree", "new-top-level", "--repo", f"id:{args.new_repo}",
                "--base-branch", repos[args.new_repo]["base_sha"], "--setup", "skip"], tuple(repos)
    data = orca_read(orca, "worktree", "show", "--worktree", f"id:{args.worktree_id}")["worktree"]
    actual = data["repoId"]
    require(data["id"] == args.worktree_id and actual in repos, "派单 Worktree 与 Task Repo 不匹配")
    if spec["task_type"] in {"implementation", "fix"}:
        require(len(repos) == 1 and repos[actual].get("workspace_mode") == "existing"
                and repos[actual]["worktree_id"] == data["id"] and data.get("isMainWorktree") is False,
                "写 Task 只能复用已绑定的开发 Worktree")
    return ["--worktree", f"id:{args.worktree_id}"], tuple(repos)


def launch(db, orca, args, spec, policy, *, gated=False):
    require_local_dispatch(policy)
    require(gated or spec["task_type"] != "merge", "合并派单必须经过候选质量门禁")
    if not gated and spec["task_type"] in {"code_review", "test"}:
        repo_ids = {repo["repo_id"] for repo in spec["repositories"]}
        for task in task_rows(orca, args.run).values():
            candidate = task_spec(task)
            if candidate.get("task_type") in {"implementation", "fix"}:
                changed_repos = {repo["repo_id"] for repo in candidate["repositories"]}
                require(not repo_ids.intersection(changed_repos), "本 Run 的实现或修复候选必须经过质量门禁")
    require(not args.effort or args.model, "--effort 需要已批准的 --model")
    require(args.item is None or args.item > 0, "--item 必须为正整数")
    flags, repo_ids = placement(orca, args, spec)
    project = project_policy(policy, spec["project"])
    assert_admission(project, spec, args.agent, repo_ids)
    retry = args.retry_of or ""
    key = (args.run, args.task, retry)
    previous = worker_ids(orca, *key[:2])
    if retry:
        report = orca_read(orca, "orchestration", "worker-show", "--dispatch", retry, "--full")
        require(previous and previous[0] == retry and report["dispatch"]["status"] == "failed"
                and proof_of_exit(orca, key, retry), "仅可重试已确认退出的最新失败 Dispatch")
    else:
        require(not previous, "此 Task 已有原生派单，请先核验原请求或用授权的 --retry-of")
        check_new_spec(spec)
    command = [*orca, "orchestration", "worker-start", "--run", args.run, "--task", args.task,
               *flags, "--agent", args.agent, "--json", "--full"]
    for name in ("model", "effort", "item", "retry_of"):
        value = getattr(args, name)
        if value is not None:
            command.extend((f"--{name.replace('_', '-')}", str(value)))
    if args.keep_open:
        command.append("--keep-open")
    authorization = approval_id(args.run, args.task, spec) if spec["task_type"] == "merge" else None
    reserve(db, key, spec, command, previous, policy["budgets"], authorization,
            approvers=project.get("merge_approvers", {}))
    return send_launch(db, key, command)


def identity(value):
    if not re.fullmatch(r"[A-Za-z0-9_.:@-]{1,200}", value):
        raise argparse.ArgumentTypeError("请输入可信来源提供的标识符")
    return value


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("init", help="初始化本地 SQLite")
    start = modes.add_parser("launch", help="执行派单准入、预算和持久化后启动本机 Worker")
    place = start.add_mutually_exclusive_group(required=True)
    place.add_argument("--worktree-id")
    place.add_argument("--new-repo", type=identity)
    start.add_argument("--agent", required=True)
    start.add_argument("--model")
    start.add_argument("--effort")
    start.add_argument("--item", type=int)
    start.add_argument("--keep-open", action="store_true")
    approve = modes.add_parser("approval-record", help="记录 Coordinator 已核实的合并审批")
    approve.add_argument("--actor", required=True, type=identity)
    approve.add_argument("--proof", required=True)
    approve.add_argument("--source", required=True, choices=["orca", "feishu", "weixin"])
    approve.add_argument("--decision", required=True, choices=["approved", "denied"])
    for mode in (start, approve, modes.add_parser("reconcile"), modes.add_parser("replay")):
        mode.add_argument("--run", required=True, type=identity)
        mode.add_argument("--task", required=True, type=identity)
        if mode is not approve:
            mode.add_argument("--retry-of", type=identity)
    modes.add_parser("reconcile-all", help="只读核对所有活跃派单，并释放已确认退出的写锁")
    claim, bind = modes.add_parser("claim"), modes.add_parser("bind")
    modes.add_parser("routes", help="只读查 Run 的入站来源及回复目标").add_argument("--run", required=True, type=identity)
    for mode in (claim, bind):
        mode.add_argument("--source", required=True, choices=["feishu", "weixin"])
        for name in ("tenant", "chat", "message"):
            mode.add_argument(f"--{name}", required=True, type=identity)
        if mode is bind:
            mode.add_argument("--token", required=True, type=identity)
            mode.add_argument("--run", required=True, type=identity)
    return parser.parse_args()


def verify_weixin_approval(db, run_id, actor, message_id):
    """微信只认当前会话、绑定属主、已认领并绑定当前 Run 的真实原消息。"""
    import feishu
    import weixin

    try:
        report = weixin.verify_message(message_id,
            feishu.session_id(os.environ.get("ORCA_AGENT_SESSION_ID")),
            feishu.weixin_inbox, feishu.weixin_terminals)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise InvalidData(f"微信审批来源未核实：{exc}") from exc
    require(report.get("verified") is True and report.get("source") == "weixin"
            and report.get("sender_id") == actor and report.get("chat") == actor
            and report.get("message") == message_id
            and report.get("reply_status") == "pending", "微信审批人或原消息未核实，须先登记再回复")
    require(any(row["source"] == "weixin" and row["tenant"] == report["tenant"]
                and row["chat"] == report["chat"] and row["message"] == message_id
                for row in claim_routes(db, run_id)), "微信审批消息未认领并绑定当前 Run")


def handle(args, db, orca):
    if args.mode == "init":
        return {"initialized": str(DEFAULT_STATE)}
    if args.mode in {"claim", "bind"}:
        key = (args.source, args.tenant, args.chat, args.message)
        return claim_event(db, key) if args.mode == "claim" else bind_event(db, key, args.token, args.run)
    if args.mode == "routes":
        return {"run_id": args.run, "routes": claim_routes(db, args.run)}
    if args.mode == "reconcile-all":
        observed = []
        for row in active_attempts(db):
            try:
                result = reconcile(db, orca, row)
                observed.append({key: result[key] for key in ("run_id", "task_id", "dispatch_id", "state")})
            except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
                observed.append({"run_id": row["run_id"], "task_id": row["task_id"], "state": "unknown",
                                 "reason": str(exc)})
        return {"observations": observed}
    if args.mode in {"launch", "approval-record"}:
        policy = read_policy()
        if args.mode == "launch":
            require_local_dispatch(policy)
        validator, _ = load_validators()
        spec = get_target(orca, args.run, args.task, validator, ready=args.mode == "launch")
        if args.mode == "launch":
            return launch(db, orca, args, spec, policy)
        require(spec["task_type"] == "merge", "审批记录只用于已核实的合并 Task")
        approvers = project_policy(policy, spec["project"]).get("merge_approvers", {})
        require(args.actor in approvers.get(args.source, ()), "合并批准人未列入当前项目及审批来源白名单")
        require(args.proof.strip(), "合并审批缺少原始消息引用")
        if args.source == "weixin":
            verify_weixin_approval(db, args.run, args.actor, args.proof)
        return record_approval(db, approval_id(args.run, args.task, spec), args.actor, args.source, args.proof, args.decision)
    if args.mode == "replay":
        require_local_dispatch(read_policy())
    key = (args.run, args.task, args.retry_of or "")
    row = get_attempt(db, key)
    require(row is not None, "未登记此派单")
    row = reconcile(db, orca, row)
    if args.mode == "replay":
        request = row["request_id"]
        require(row["state"] == "unknown" and not row["dispatch_id"] and request,
                "仅可回放有原生请求 ID 且尚无对应 Dispatch 的未知启动")
        native = orca_read(orca, "orchestration", "request-show", "--request", request, "--full")
        require(native.get("requestId") == request and native.get("state") in {"pending", "completed"},
                "Orca 缺少可回放的原请求回执，写锁保留")
        require(native["state"] == "completed" or process_is_gone(row["owner_pid"]),
                "原启动进程仍可能活跃，请等待原请求")
        command = json.loads(row["command"])
        update_attempt(db, key, "reserved", expected="unknown")
        return send_launch(db, key, [*command, "--retry-request", request])
    return {key: row[key] for key in ("run_id", "task_id", "request_id", "dispatch_id", "state")}


def main():
    args = parse_args()
    try:
        with connect(DEFAULT_STATE) as db:
            result = handle(args, db, orca_command())
    except (ImportError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"BLOCKED：{exc}", file=sys.stderr)
        return 1
    if isinstance(result, int):
        return result
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
