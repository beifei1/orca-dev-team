"""核验微信 ClawBot 桥接入站消息，并经插件自带 CLI 向绑定属主推送异步回执。

只读插件状态目录，不修改插件源码或状态。

作者：wangzhichao
创建日期：2026-12-15
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess


STATE = Path(os.environ.get("ORCA_WEIXIN_STATE_DIR", "").strip() or Path.home() / ".orca-weixin")
PLUGINS = Path.home() / "Library/Application Support/orca/plugins"
PLUGIN = PLUGINS / "lukechu88.weixin-clawbot"
RD_PLUGIN = PLUGINS / "local.weixin-rd"
RECEIPTS = Path(__file__).resolve().parents[1] / ".harness" / "weixin-receipts"
SYSTEM_CA = Path("/etc/ssl/cert.pem")
MESSAGE = re.compile(r"msg_[a-zA-Z0-9]+")
TERMINAL = re.compile(r"term_[a-zA-Z0-9_-]+")
BRIDGE_TITLE = re.compile(r"wechat|weixin|claw|bridge", re.IGNORECASE)


def read_state(name, default):
    path = STATE / name
    if not path.is_file():
        return default
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, type(default)) else default


def account_binding():
    account = read_state("account.json", {})
    tenant, owner = account.get("accountId"), account.get("ownerUserId")
    if not all(isinstance(value, str) and value.strip() for value in (tenant, owner)):
        raise ValueError("微信桥接未绑定")
    return tenant, owner


def binding():
    """返回桥接账号、唯一属主和可选的配置终端。"""
    tenant, owner = account_binding()
    handle = read_state("config.json", {}).get("terminalHandle")
    return tenant, owner, handle.strip() if isinstance(handle, str) else None


def target(tenant, chat):
    """仅认领时的账号和属主仍与当前绑定一致才可推送。"""
    try:
        bound_tenant, owner = account_binding()
    except (OSError, ValueError):
        return ()
    return ("weixin", chat) if (tenant, chat) == (bound_tenant, owner) else ()


def terminal_state(handle, read_terminals):
    """返回在线状态与桥接标题匹配结果，读取失败时在线状态未知。"""
    if read_terminals is None:
        return None, False
    try:
        rows = read_terminals()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None, False
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None, False
    matches = [row for row in rows if row.get("handle") == handle]
    if not matches:
        return False, False
    if len(matches) != 1:
        return None, False
    row = matches[0]
    if row.get("orphaned") is True or row.get("connected") is False:
        return False, False
    if row.get("connected") is not True or row.get("orphaned", False) is not False:
        return None, False
    title = row.get("title")
    return True, isinstance(title, str) and bool(BRIDGE_TITLE.search(title))


def reply_status(message_id, sender, recipient, rows):
    if message_id in read_state("delivered-reqs.json", {}):
        return "delivered"
    try:
        status = (RECEIPTS / message_id).read_text(encoding="ascii")
    except FileNotFoundError:
        status = None
    if status in ("sent", "queued"):
        return status
    # Orca 的 full 信箱暴露 thread_id，桥接插件也用它匹配普通回执。
    for reply in rows:
        if not isinstance(reply, dict) or reply.get("thread_id") != message_id:
            continue
        if (reply.get("from_handle"), reply.get("to_handle"), reply.get("type")) != (
                recipient, sender, "status"):
            continue
        body = reply.get("body")
        if (isinstance(body, str) and body.strip() not in ("", "NO_REPLY")
                and not re.search(r"\bended its turn without\b", body, re.IGNORECASE)):
            return "queued"
    return "pending" if status is None else "unknown"


def verify_message(message_id, session, read_inbox, read_terminals=None):
    """核对本会话的微信来信、桥接终端、属主登记和回执状态。"""
    if not isinstance(message_id, str) or not MESSAGE.fullmatch(message_id):
        raise ValueError("微信消息 ID 无效")
    if not isinstance(session, str) or not session.strip():
        raise ValueError("缺少当前 Orca 会话标识")
    tenant, owner, handle = binding()
    rows = list(read_inbox())
    matches = [row for row in rows if isinstance(row, dict) and row.get("id") == message_id]
    if len(matches) != 1:
        raise ValueError("Orca 信箱未唯一找到该消息")
    row = matches[0]
    sender, subject = row.get("from_handle"), row.get("subject")
    if (not isinstance(sender, str) or not TERMINAL.fullmatch(sender) or row.get("type") != "question"
            or row.get("to_handle") != f"orca_session_id:{session}"
            or not isinstance(subject, str) or not subject.startswith("微信")):
        raise ValueError("非桥接投递到本会话的微信消息")
    pending = read_state("pending-reqs.json", {})
    status = reply_status(message_id, sender, row["to_handle"], rows)
    previous = None
    if message_id in pending:
        entry = pending[message_id]
        if not isinstance(entry, dict) or entry.get("fromUserId") != owner:
            raise ValueError("微信发送人不是绑定属主")
        prior = entry.get("previous")
        if isinstance(prior, str) and MESSAGE.fullmatch(prior) and prior != message_id:
            previous = prior
    elif status != "delivered":
        raise ValueError("桥接未登记该消息")
    online, named_bridge = terminal_state(sender, read_terminals)
    if sender != handle and not named_bridge:
        raise ValueError("非桥接投递到本会话的微信消息")
    return {"verified": True, "source": "weixin", "tenant": tenant, "chat": owner,
            "message": message_id, "sender_id": owner, "from_handle": sender,
            "bridge_source": "config" if sender == handle else "auto", "bridge_online": online,
            "replied": status in ("delivered", "sent"), "reply_status": status,
            "related_messages": [previous] if previous else []}


def cli_path():
    plugin = RD_PLUGIN if (RD_PLUGIN / "current").is_file() else PLUGIN
    current = (plugin / "current").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", current):
        raise ValueError("微信插件版本指针无效")
    path = plugin / current / "bin" / "orca-weixin.mjs"
    if not path.is_file():
        raise ValueError("微信插件缺少发送 CLI")
    return path


def push(chat, text, *, tenant=None):
    """主动推送，仅限绑定属主。插件 CLI 无幂等键，调用方负责去重。"""
    bound_tenant, owner = account_binding()
    if chat != owner or (tenant is not None and tenant != bound_tenant):
        raise ValueError("微信推送目标不是绑定属主")
    if not text.strip():
        raise ValueError("微信推送正文为空")
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    env = os.environ.copy()
    env["ORCA_WEIXIN_STATE_DIR"] = str(STATE.resolve())
    if not env.get("NODE_EXTRA_CA_CERTS") and SYSTEM_CA.is_file():
        env["NODE_EXTRA_CA_CERTS"] = str(SYSTEM_CA)
    env.pop("NODE_TLS_REJECT_UNAUTHORIZED", None)
    try:
        subprocess.run([node, str(cli_path()), "send", "--to", chat, "--text", text, "--bot", "狗头军师"],
                       stdin=subprocess.DEVNULL, capture_output=True, env=env, check=True, timeout=60)
    except subprocess.SubprocessError:
        raise ValueError("微信插件推送失败或结果未确认") from None


def reply_message(message_id, session, text, read_inbox, read_terminals, reply_orca):
    """先核验，再独占回执尝试。结果未知时保留记录以阻止重发。"""
    verified = verify_message(message_id, session, read_inbox, read_terminals)
    status = verified["reply_status"]
    if status == "unknown":
        raise ValueError("微信回执结果未确认，请在原会话核对")
    if status != "pending":
        return {**verified, "duplicate": True}
    if not text.strip():
        raise ValueError("微信回执正文为空")
    online = verified["bridge_online"]
    if online is None:
        raise ValueError("无法确认微信来信终端在线状态")
    RECEIPTS.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        receipt = (RECEIPTS / message_id).open("x", encoding="ascii")
    except FileExistsError:
        raise ValueError("已有微信回执尝试，请重新核验状态") from None
    with receipt:
        # 先持久化占位。中断后空记录按结果未知处理。
        dir_fd = os.open(RECEIPTS, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        if message_id in read_state("delivered-reqs.json", {}):
            return {**verified, "replied": True, "reply_status": "delivered", "duplicate": True}
        if online and reply_orca(message_id, text):
            status, route = "queued", "orca"
        else:
            status = reply_status(message_id, verified["from_handle"], f"orca_session_id:{session}", read_inbox())
            if status in ("delivered", "queued"):
                return {**verified, "replied": status == "delivered", "reply_status": status, "duplicate": True}
            # 插件的 --req 会提前写入 delivered。直接推送由本地回执记录去重。
            push(verified["chat"], text, tenant=verified["tenant"])
            status, route = "sent", "push"
        receipt.write(status)
        receipt.flush()
        os.fsync(receipt.fileno())
    return {**verified, "replied": status == "sent", "reply_status": status,
            "duplicate": False, "route": route}
