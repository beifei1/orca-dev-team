# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema==4.26.0", "PyYAML==6.0.3"]
# ///
"""只读核对团队配置、本机 Orca、项目基线和可选集成，输出安装差异。

作者：wangzhichao
创建日期：2026-12-29
"""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

import yaml
from jsonschema.exceptions import SchemaError

import harness
from harness_state import DEFAULT_STATE, ROOT, read_state
import knowledge_sync as knowledge
from permissions import ROLE_LIMITS
from project_registry import read_registry
from validate import load_validators, read_json


DIRECTOR = "狗头军师(研发总监)"
BRIDGE = "local.feishu-agent-bridge"
BRIDGE_HASH = "516399828f2589a535ee583dcd96d93f1429cd5ed8ecaddfd7fcb3e8553d895e"


def orca(*args):
    proc = subprocess.run([*harness.orca_command(), *args, "--json"],
                          capture_output=True, timeout=60)
    data = json.loads(proc.stdout)
    if proc.returncode or not data.get("ok"):
        raise ValueError(f"orca {' '.join(args)}: {data.get('error', {}).get('code', proc.returncode)}")
    return data["result"]


def check_state(report):
    if not DEFAULT_STATE.exists():
        report["state"] = "未初始化"
        report["warnings"].append("尚未初始化 Harness，请先核对安装目录")
        return
    with read_state(DEFAULT_STATE) as db:
        counts = dict(db.execute("SELECT state,count(*) FROM dispatches "
                                 "WHERE state IN ('reserved','started','unknown') GROUP BY state"))
        locks = db.execute("SELECT count(*) FROM repo_locks").fetchone()[0]
    report["state"] = {"unsettled": counts, "repo_locks": locks}
    if counts or locks:
        report["warnings"].append(f"未结派单 {sum(counts.values())}，写锁 {locks}，先核对原事项，保留状态")


def check_routes(policy, installed, catalog, report):
    routes = yaml.safe_load((ROOT / "models.yaml").read_text(encoding="utf-8"))["routes"]
    if not routes.get("Coordinator"):
        report["errors"].append("缺少 Coordinator 路由")
    if not policy["projects"]:
        report["warnings"].append("尚未授权任何项目")
    for role in ROLE_LIMITS:
        available = set()
        for route in routes[role]:
            agent, model, effort = (route[k] for k in ("agent", "model_id", "effort"))
            if not all(isinstance(x, str) and x.strip() for x in (route["scenario"], agent, model, effort)):
                raise ValueError(f"{role} 路由字段无效")
            if model == "default" and effort != "default":
                report["errors"].append(f"{role}/{agent} 指定强度须显式指定模型")
            elif installed is not None and agent not in installed:
                report["warnings"].append(f"{role}/{agent} 未安装")
            elif model == "default":
                report["warnings"].append(f"{role}/{agent} 默认模型和强度须另核")
                available.add(agent)
            elif catalog is not None and ((agent, model) not in catalog or
                    (effort != "default" and effort not in catalog[agent, model])):
                report["warnings"].append(f"{role}/{agent}/{model}/{effort} 未在当前目录确认")
            else:
                available.add(agent)
        for project_id, settings in policy["projects"].items():
            rule = settings["roles"].get(role)
            if not rule or "local" not in rule["environments"]:
                continue
            if not available.intersection(rule["agents"]):
                report["errors"].append(f"{project_id}/{role} 本机路由与白名单无交集")


def baseline(path, branch):
    root = knowledge.git(path, ["rev-parse", "--show-toplevel"], str(path)).stdout
    if Path(os.fsdecode(root).rstrip("\n")).resolve() != path or not branch:
        raise ValueError(f"根目录或默认分支无效：{path}")
    ref = f"refs/heads/{branch}"
    knowledge.git(path, ["check-ref-format", ref], ref)
    sha = knowledge.git(path, ["rev-parse", "--verify", ref + "^{commit}"], ref)
    return {ref: sha.stdout.decode().strip()}


def check_repos(registry, policy, report):
    repos = {r["id"]: r for r in orca("repo", "list")["repos"]}
    for project_id, project in registry.items():
        allowed = policy["projects"].get(project_id, {}).get("repositories", [])
        for repo_id, repo in project["repositories"].items():
            label = f"{project_id}/{repo['name']}"
            path = Path(repo["path"]).expanduser().resolve()
            entry = repos.get(repo_id)
            if not entry or entry.get("kind") != "git" or Path(entry["path"]).resolve() != path:
                report["errors"].append(f"{label} Orca UUID、类型或路径不符")
            if repo_id not in allowed:
                report["warnings"].append(f"{label} 未开放派单")
            branch = repo.get("default_baseline_branch") or project.get("default_baseline_branch")
            try:
                report["baselines"][label] = baseline(path, branch)
            except (OSError, ValueError, knowledge.MaintenanceError):
                report["errors"].append(f"{label} 检查 Git 根目录和本地分支 {branch}")
            profile = policy["validation"].get(repo_id, {})
            executor = policy["projects"].get(project_id, {}).get("roles", {}).get("Executor", {})
            if "merge" in executor.get("task_types", []) and not profile.get("commands"):
                report["warnings"].append(f"{label} 未登记合并验证命令")
            for item in profile.get("readable_paths", []):
                if not Path(item).is_absolute() or not Path(item).exists():
                    report["warnings"].append(f"{label} 核对 readable_paths 中的 {item}")


def check_qmd(registry, report):
    policy = knowledge.read_policy(ROOT / "policies/qmd.json")
    root, config, db = knowledge.settings(policy)
    tool = policy["qmd"]
    if not os.access(tool["executable"], os.X_OK):
        report["errors"].append("找不到策略指定的 QMD 可执行文件")
    state = knowledge.load_state(DEFAULT_STATE.parent / "knowledge-sync/state.json")
    if state.get("pending"):
        report["warnings"].append("知识维护有 pending，保留检查点")
    collections = {"_shared": policy["knowledge"]["shared_collection"]}
    for project in policy["projects"]:
        name = project["id"]
        collections[name] = registry[name]["qmd_collection"]
        knowledge.snapshot(project, state["projects"].get(name), root)
    configured = yaml.safe_load(config.read_text(encoding="utf-8"))["collections"]
    if len(set(collections.values())) != len(collections):
        report["errors"].append("QMD 集合重名")
    for name, collection in collections.items():
        path = root if name == "_shared" else root / "projects" / name
        item = configured.get(collection, {})
        if item.get("path") != str(path) or item.get("pattern") != ("*.md" if name == "_shared" else "**/*.md"):
            report["errors"].append(f"QMD {collection} 路径或匹配规则不符")
    report["index_healthy"] = knowledge.index_health(db, collections, root)
    if not report["index_healthy"]:
        report["errors"].append("QMD 索引或向量覆盖未通过")


def check_bridge(report):
    plugins = {p["pluginKey"]: p for p in orca("plugin", "list")["plugins"]}
    plugin = plugins.get(BRIDGE, {})
    if plugin.get("status") != "running" or plugin.get("needsReconsent"):
        report["errors"].append("飞书本地插件未运行或需要重新授权")
    if plugin.get("source", {}).get("contentHash") != BRIDGE_HASH:
        report["errors"].append("飞书插件与随附版本不一致，核对来源")
    for key, item in plugins.items():
        if key != BRIDGE and key.endswith(".feishu-agent-bridge") and item["status"] != "disabled":
            report["warnings"].append(f"核对 {key} 是否重复连接同一应用")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--files-only", action="store_true", help="只检查配置和 Schema，不访问运行端")
    parser.add_argument("--feishu", action="store_true", help="核对桥接插件，不读取凭据或发消息")
    parser.add_argument("--qmd", action="store_true", help="核对已授权知识目录、稳定来源和索引")
    args = parser.parse_args()
    if args.files_only and (args.qmd or args.feishu):
        parser.error("--files-only 不与集成检查混用")
    report = {"errors": [], "warnings": [], "baselines": {}}
    try:
        load_validators("quality-gate")
        if read_json(ROOT / "projects.json") == {"version": 1, "projects": {}}:
            # 空包可做基础安装检查，派单入口依然要求有效的非空注册表。
            registry, policy = {}, read_json(harness.POLICY_PATH)
            if (policy.get("local_worker_dispatch_enabled") is not False or
                    policy.get("projects") != {} or policy.get("validation") != {}):
                raise ValueError("空注册表必须关闭派单并清空项目和验证授权")
            report["setup"] = "待接入项目，尚不可派单"
        else:
            registry, policy = read_registry(), harness.read_policy()
        ZoneInfo(policy["budgets"]["timezone"])
        report.update(projects=list(registry), dispatch_enabled=policy["local_worker_dispatch_enabled"])
        installed = catalog = None
        if not args.files_only:
            if sys.platform != "darwin":
                raise ValueError("运行端检查仅支持 macOS")
            check_state(report)
            status = orca("status")
            if status["runtime"]["state"] != "ready" or status["graph"]["state"] != "ready":
                raise ValueError("Orca 本机 runtime 或 graph 尚未就绪")
            skills = {s["name"] for s in orca("skills", "installed")["skills"]}
            for missing in sorted({"orca-cli", "orchestration"} - skills):
                report["errors"].append(f"缺少技能 {missing}")
            installed = {a["id"] for a in orca("agent", "installed")["agents"]}
            report["agents"] = sorted(installed)
            bots = Counter(b["name"] for b in orca("bot", "list")["bots"] if not b["paused"])
            if bots[DIRECTOR] != 1:
                report["errors"].append(f"可用总监应为 1 个，核对 {DIRECTOR} 的实际名称和绑定")
            if args.qmd and bots["知识库管理"] + bots["知识库管理员"] != 1:
                report["errors"].append("核对可用知识库管理 Bot 的名称和唯一性")
            if not installed:
                report["warnings"].append("未发现本机 Agent，不能启动 Worker")
            if registry:
                check_repos(registry, policy, report)
                catalog = {}
                if installed:
                    try:
                        catalog = {(a["agent"], m["id"]): {e["value"] for e in m.get("efforts") or []}
                                   for a in orca("agent", "models") for m in a["models"]}
                    except (ValueError, subprocess.TimeoutExpired):
                        report["warnings"].append("模型目录不可用，显式路由未核实，默认值需另核")
        check_routes(policy, installed, catalog, report)
        if args.feishu:
            check_bridge(report)
        if args.qmd:
            check_qmd(registry, report)
    except (ValueError, OSError, sqlite3.Error, KeyError, AttributeError, TypeError, yaml.YAMLError,
            subprocess.TimeoutExpired, knowledge.MaintenanceError, SchemaError) as exc:
        message = str(exc).split("\n", 1)[0][:240]
        report["errors"].append(f"{type(exc).__name__}: {message}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    sys.exit(main())
