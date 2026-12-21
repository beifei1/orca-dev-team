"""核验飞书、微信入站消息，并向已绑定的原渠道或属主投递待确认通知。

作者：wangzhichao
创建日期：2026-12-15
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

import weixin
from harness_state import read_state


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT / ".harness" / "state.sqlite3"
FEISHU_AUTOMATION = "10af0897-9ed1-4cac-afeb-fbfee8f2d548"
BOT_HOME = Path.home() / ".orca/bots/bot-8"
ORCA = (os.environ.get("ORCA_CLI_COMMAND") or "orca", "--environment", "local")
WAITING = {"blocked", "waiting"}
CLEAR = {"working", "done", "ended"}


def native_json(command, *args, input_text=None):
    result = subprocess.run([*command, *args], input=input_text, capture_output=True, text=True,
                            encoding="utf-8", check=True, timeout=10)
    response = json.loads(result.stdout)
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise ValueError("原生命令返回错误")
    return response


def session_id(value):
    return (value or "").removeprefix("orca_session_id:").removeprefix("structured-agent-session-")


def weixin_inbox():
    return native_json(ORCA, "orchestration", "inbox", "--full", "--limit", "200", "--json")["result"]["messages"]


def weixin_terminals():
    limit = 1000
    result = native_json(ORCA, "terminal", "list", "--limit", str(limit), "--json")["result"]
    terminals = result["terminals"]
    if result.get("truncated") or len(terminals) >= limit:
        raise ValueError("Orca 终端列表不完整")
    return terminals


def weixin_reply_orca(message_id, body):
    """仅终端不存在且无已提交证据时允许转为微信直推。"""
    failed = "Orca 微信回执结果未确认，请在原会话核对"
    try:
        result = subprocess.run([*ORCA, "orchestration", "reply", "--id", message_id,
                                 "--body-file", "-", "--json"],
                                input=body, capture_output=True, text=True, encoding="utf-8", timeout=10)
        response = json.loads(result.stdout or result.stderr)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError(failed) from None
    if isinstance(response, dict):
        if result.returncode == 0 and response.get("ok") is True:
            return True
        error = response.get("error")
        if response.get("ok") is False and isinstance(error, dict) and error.get("code") == "terminal_not_found":
            data = error.get("data", {})
            if isinstance(data, dict) and data.get("effectsApplied", False) is False:
                return False
    raise ValueError(failed)


def thread_target(message):
    if re.fullmatch(r"om_[a-zA-Z0-9]+", message or ""):
        return ("+messages-reply", "--message-id", message, "--reply-in-thread")
    return ()


def bound_threads(db):
    """按认领来源取回执目标：飞书回原消息线程，微信回绑定属主。"""
    threads = {}
    chats = {}
    for source, ref, tenant, chat, message in db.execute(
        "SELECT source, run_id, tenant, chat, message FROM inbox_claims "
        "WHERE source IN ('feishu', 'weixin') AND run_id IS NOT NULL ORDER BY created_at, rowid"
    ):
        if source == "weixin":
            target = weixin.target(tenant, chat)
        elif tenant and re.fullmatch(r"oc_[a-zA-Z0-9]+", chat):
            target = thread_target(message)
        else:
            target = ()
        if not target:
            continue
        ref = session_id(ref)
        if chats.setdefault(ref, (source, tenant, chat)) == (source, tenant, chat):
            threads.setdefault(ref, target)
        else:
            threads[ref] = ()  # 同一会话的跨群绑定有歧义，不猜测收件人。
    return threads


def event_message(run):
    """仅接受研发自动化的真实事件，文件路径由原生调用 ID 确定。"""
    event = run.get("event") or {}
    if (run.get("automationId"), run.get("trigger"), event.get("source"), event.get("event")) != (
        FEISHU_AUTOMATION, "event", "webhook", "call"
    ):
        raise ValueError("非研发 Webhook 事件，手动运行禁止认领和回复")
    webhook = event.get("webhook") or {}
    call = webhook.get("callId") or ""
    name = f"webhook-calls/{call}.untrusted.json"
    if (webhook.get("sample") or not re.fullmatch(r"call_[a-zA-Z0-9_-]+", call)
            or webhook.get("file") != name):
        raise ValueError("调用文件与 Orca 事件不匹配")
    path = BOT_HOME / name
    if path.is_symlink() or path.resolve().parent != BOT_HOME.resolve() / "webhook-calls":
        raise ValueError("调用文件路径无效")
    payload = json.loads(path.read_text(encoding="utf-8"))["payload"]
    if payload.get("truncated") or not payload.get("receivedAt") or payload["receivedAt"] != run["scheduledFor"]:
        raise ValueError("调用已截断或与本轮时间不符")
    body = payload["body"]["value"]
    if isinstance(body, str):
        body = json.loads(body)
    if "source" in body and "content" in body and "message_id" not in body:
        body = body["content"]
        if isinstance(body, str):
            body = json.loads(body)
    kind = body.get("type") or body.get("header", {}).get("event_type")
    event = body.get("event", body)
    message = event.get("message", event)
    sender = event.get("sender", event)
    sender_id = sender.get("sender_id")
    if isinstance(sender_id, dict):
        sender_id = sender_id.get("open_id")
    mid, chat = message.get("message_id"), message.get("chat_id")
    if (kind != "im.message.receive_v1" or sender.get("sender_type") != "user"
            or not thread_target(mid) or not re.fullmatch(r"oc_[a-zA-Z0-9]+", chat or "")
            or not re.fullmatch(r"ou_[a-zA-Z0-9]+", sender_id or "")):
        raise ValueError("非有效飞书用户消息")
    # 平铺事件没有租户字段。用机器人读取原消息，独立核对会话、发送人和租户。
    response = native_json(("lark-cli",), "api", "GET", f"/open-apis/im/v1/messages/{mid}", "--as", "bot")
    original, = response["data"]["items"]
    author = original["sender"]
    tenant = author["tenant_key"]
    if (original.get("deleted") or not isinstance(tenant, str) or not tenant.strip()
            or author.get("sender_type") != "user"
            or (original["message_id"], original["chat_id"], author["id"]) != (mid, chat, sender_id)
            or any(field and field != tenant for field in
                   (body.get("tenant_key"), body.get("header", {}).get("tenant_key"), sender.get("tenant_key")))):
        raise ValueError("飞书原消息与入站事件不一致")
    if original.get("msg_type") == "text" and not message.get("mentions"):
        content = message.get("content")
        if message is not event and isinstance(content, str):
            content = json.loads(content)
        if isinstance(content, dict):
            content = content["text"]
        if content != json.loads(original["body"]["content"])["text"]:
            raise ValueError("飞书正文与入站事件不一致")
    related = [original.get(field) for field in ("parent_id", "root_id")]
    return {"verified": True, "source": "feishu", "call_id": call, "file": name, "tenant": tenant,
            "chat_id": chat, "message_id": mid, "chat": chat, "message": mid, "sender_id": sender_id,
            "related_messages": [ref for ref in related if ref != mid and thread_target(ref)]}


def intake_context(report, path):
    """按核验后的渠道、租户和会话查重复及引用。只返回原生 Run 引用，不加载历史正文。"""
    if report.get("verified") is not True or report.get("source") not in ("weixin", "feishu"):
        raise ValueError("入站来源未核验")
    scope = (report["source"], report["tenant"], report["chat"])
    refs = list(dict.fromkeys([report["message"], *report.get("related_messages", [])]))
    rows = {}
    if path.is_file():
        with read_state(path) as db:
            for ref in refs:
                row = db.execute(
                    "SELECT run_id FROM inbox_claims WHERE source=? AND tenant=? AND chat=? AND message=?",
                    (*scope, ref)).fetchone()
                if row:
                    rows[ref] = row["run_id"]
    runs = set(rows.values())
    if any(not re.fullmatch(r"run_[0-9a-f]{12,32}", run or "") for run in runs) or len(runs) > 1:
        route = "check"
    elif report["message"] in rows:
        route = "duplicate"
    elif runs:
        route = "follow_up"
    else:
        route = "unmatched"
    return {**report, "route": route, "run_id": next(iter(runs)) if route in ("follow_up", "duplicate") else None,
            "analysis_role": "Analyst"}


def verify_webhook():
    session = session_id(os.environ.get("ORCA_AGENT_SESSION_ID"))
    if not session:
        raise ValueError("缺少当前 Orca 会话标识")
    runs = native_json(ORCA, "automations", "runs", "--id", FEISHU_AUTOMATION, "--limit", "100", "--json")
    matches = [run for run in runs["result"]["runs"]
               if session in (run.get("chatSessionId"), run.get("terminalSessionId"))]
    if len(matches) != 1:
        raise ValueError("当前会话未唯一绑定研发自动化运行")
    return event_message(matches[0])


def notify_approvals(path, owner, check=False):
    """读取原生待确认状态，向任务来源或固定属主发送一次回执。"""
    summary = {"pending": 0, "sent": 0, "errors": []}
    if not path.is_file():
        return summary
    dm = ("+messages-send", "--user-id", owner) if owner else ()
    projects = json.loads((ROOT / "projects.json").read_text(encoding="utf-8"))["projects"]
    repositories = {key: repo["name"] for project in projects.values() for key, repo in project["repositories"].items()}
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode={'ro' if check else 'rw'}", uri=True, timeout=8)

    def read(label, command, *args):
        try:
            return native_json(command, *args)
        except (OSError, ValueError, subprocess.SubprocessError):
            summary["errors"].append(label)
            return None

    def notice(key, target, message, state):
        if state not in WAITING | CLEAR or (state in WAITING and not target):
            return
        pending = state in WAITING
        if check:
            summary["pending"] += int(pending)
            return
        key = sha256(key.encode()).hexdigest()
        with db:
            if not pending:
                db.execute("UPDATE approval_notices SET active=0 WHERE key=? AND active=1", (key,))
                return
            db.execute("""INSERT INTO approval_notices VALUES (?, 1, 1, 0)
                ON CONFLICT(key) DO UPDATE SET episode=episode+1, active=1, sent=0 WHERE active=0""", (key,))
            episode, sent = db.execute("SELECT episode, sent FROM approval_notices WHERE key=?", (key,)).fetchone()
        summary["pending"] += 1
        if sent:
            return
        token = sha256(f"{key}:{episode}".encode()).hexdigest()[:48]
        try:
            if target[0] == "weixin":
                weixin.push(target[1], message)
            else:
                native_json(("lark-cli",), "im", *target, "--as", "bot", "--text", "-",
                            "--idempotency-key", token, "--format", "json", input_text=message)
        except (OSError, ValueError, subprocess.SubprocessError):
            summary["errors"].append("微信投递" if target[0] == "weixin" else "飞书投递")
            return
        with db:
            db.execute("UPDATE approval_notices SET sent=1 WHERE key=? AND episode=?", (key, episode))
        summary["sent"] += 1

    try:
        threads = bound_threads(db)
        if not check:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS approval_notices (
                    key TEXT PRIMARY KEY, episode INTEGER NOT NULL, active INTEGER NOT NULL, sent INTEGER NOT NULL
                )""")
        agents = read("Orca 会话", ORCA, "agent", "list", "--json")
        terminals = read("Orca 终端", ORCA, "terminal", "list", "--limit", "100", "--json") if agents else None
        terminal_map = {(row.get("worktreeId"), row.get("recordedPaneKey")): row["handle"]
                        for row in (terminals or {}).get("result", {}).get("terminals", [])
                        if row.get("connected") and row.get("recordedPaneKey")}
        gate_routes = {ref: (target, None) for ref, target in threads.items()
                       if re.fullmatch(r"run_[a-f0-9]{12,32}", ref)}
        workers = None
        if dm or gate_routes:
            workers = read("Orca 研发成员", ORCA, "orchestration", "worker-list", "--limit", "100", "--full", "--json")
        worker_threads = {}
        for worker in (workers or {}).get("result", {}).get("workers", []):
            handle = worker.get("agentTerminalHandle")
            run_id = worker.get("runId")
            if handle and run_id in gate_routes:
                target = gate_routes[run_id][0]
                key = session_id(handle)
                if worker_threads.setdefault(key, target) != target:
                    worker_threads[key] = ()
        scoped_handles = {}
        intake = {}
        for agent in (agents or {}).get("result", {}).get("agents", []):
            if agent.get("hostId") != "local":
                continue
            workspace = agent.get("worktreeId") or ""
            repo = repositories.get(workspace.partition("::")[0])
            session = session_id(agent.get("orcaSessionId"))
            terminal = terminal_map.get((workspace, agent.get("paneKey")))
            identity = terminal or session
            target = threads.get(identity, threads.get(session, worker_threads.get(
                identity, worker_threads.get(session, dm if repo else ()))))
            state = agent.get("state")
            if repo:
                for handle in (terminal, session, f"orca_session_id:{session}" if session else None):
                    if handle:
                        scoped_handles[handle] = repo
            if not identity:
                continue
            if (workspace == "folder:fcd0ba7f-a37c-4921-b766-f8f6174e7a49" and session and not target):
                if state in WAITING:
                    intake[session] = state
                else:
                    notice(f"intake:{session}", (), "", state)
            if agent.get("kind") != "terminal" or terminals is not None:
                notice(f"agent:{identity}", target,
                       f"【Orca · {repo or '研发任务'} · {identity.removeprefix('term_')[:10]}】会话正在等待你。是否允许继续？请在 Orca 查看并确认。", state)

        if intake:
            runs = read("飞书入口运行", ORCA, "automations", "runs", "--id", FEISHU_AUTOMATION, "--limit", "100", "--json")
            for run in (runs or {}).get("result", {}).get("runs", []):
                session = session_id(run.get("chatSessionId") or run.get("terminalSessionId"))
                if session not in intake or run.get("trigger") != "event":
                    continue
                try:
                    target = thread_target(event_message(run)["message_id"])
                except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
                    summary["errors"].append("飞书原消息")
                    continue
                if target:
                    notice(f"intake:{session}", target,
                           "【狗头军师】这条研发任务在派单前需要你确认。是否允许继续？请在 Orca 打开本轮 Bot 会话查看并处理。",
                           intake.pop(session))
        if dm and scoped_handles:
            runs = read("Orca 研发运行", ORCA, "orchestration", "run-list", "--limit", "100", "--full", "--json")
            worker_repos = {worker["runId"]: scoped_handles[worker["agentTerminalHandle"]]
                            for worker in (workers or {}).get("result", {}).get("workers", [])
                            if worker.get("agentTerminalHandle") in scoped_handles}
            for run in (runs or {}).get("result", {}).get("runs", []):
                repo = scoped_handles.get(run.get("coordinator_handle"), worker_repos.get(run["id"]))
                if repo and re.fullmatch(r"run_[a-f0-9]{12,32}", run["id"]):
                    gate_routes.setdefault(run["id"], (dm, repo))
        for run_id, (target, repo) in gate_routes.items():
            if not target:
                continue
            gates = read("Orca 决策门禁", ORCA, "orchestration", "gate-list", "--run", run_id,
                         "--status", "pending", "--full", "--json")
            if (gates or {}).get("result", {}).get("runId") != run_id:
                continue
            for gate in gates["result"]["gates"]:
                gate_id = gate.get("id") or gate.get("gateId")
                if re.fullmatch(r"[a-zA-Z0-9_-]{3,80}", gate_id or "") and gate.get("status") == "pending":
                    instruction = (
                        "可直接在微信回复本事项及明确的授权操作、范围和版本；研发总监核验后处理，无需在 Orca 重复确认。"
                        if target[0] == "weixin" else "是否批准？请在 Orca 查看问题并选择。"
                    )
                    notice(f"gate:{run_id}:{gate_id}", target,
                           f"【Orca · {repo or '研发任务'} · {run_id}】决策门禁 {gate_id} 等待确认。{instruction}", "blocked")
        return summary
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description="飞书、微信入口校验与 Orca 回执")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("verify-webhook")
    actions.add_parser("verify-weixin").add_argument("--message", required=True)
    reply = actions.add_parser("reply-weixin", help="核验并回复当前会话的微信来信")
    reply.add_argument("--message", required=True)
    reply.add_argument("--text-file", required=True)
    push = actions.add_parser("push-weixin", help="向绑定微信属主推送异步回执")
    push.add_argument("--chat", required=True)
    push.add_argument("--text-file", required=True)
    notify = actions.add_parser("notify-approvals")
    notify.add_argument("--check", action="store_true", help="只统计，不投递")
    args = parser.parse_args()
    try:
        if args.action == "verify-webhook":
            report = verify_webhook()
        elif args.action == "verify-weixin":
            report = weixin.verify_message(args.message, session_id(os.environ.get("ORCA_AGENT_SESSION_ID")),
                                           weixin_inbox, weixin_terminals)
        elif args.action == "reply-weixin":
            report = weixin.reply_message(args.message, session_id(os.environ.get("ORCA_AGENT_SESSION_ID")),
                                          Path(args.text_file).read_text(encoding="utf-8"),
                                          weixin_inbox, weixin_terminals, weixin_reply_orca)
        elif args.action == "push-weixin":
            weixin.push(args.chat, Path(args.text_file).read_text(encoding="utf-8"))
            report = {"sent": True, "source": "weixin", "chat": args.chat}
        else:
            owner = os.environ.get("ORCA_APPROVAL_OWNER_OPEN_ID", "")
            if owner and not re.fullmatch(r"ou_[a-zA-Z0-9]+", owner):
                raise ValueError("无效的飞书属主 ID")
            report = notify_approvals(DEFAULT_STATE, owner, args.check)
        if args.action in ("verify-webhook", "verify-weixin"):
            report = intake_context(report, DEFAULT_STATE)
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
