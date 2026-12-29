# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema==4.26.0", "PyYAML==6.0.3"]
# ///
"""打包空白研发团队，发现本机 Orca 资源，按选定仓库和模型初始化新副本。

作者：wangzhichao
创建日期：2026-12-29
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import zipfile

import yaml

from doctor import ROOT, baseline, orca
from knowledge_sync import MaintenanceError
from permissions import ROLE_LIMITS
from project_registry import REPO_ID, SLUG, read_registry


def empty_config():
    roles = {name: [] for name in ROLE_LIMITS}
    roles["Coordinator"] = [{"scenario": "总监 Bot 现有绑定", "agent": "existing_binding",
                             "model_id": "default", "effort": "default"}]
    return {
        "projects.json": {"version": 1, "projects": {}},
        "models.yaml": {"routes": roles},
        "policies/harness.json": {
            "local_worker_dispatch_enabled": False, "projects": {}, "validation": {},
            "budgets": {"timezone": "Asia/Shanghai", "team_daily_launches": 60, "project_daily_launches": 24},
        },
    }


def encode(name, data):
    if name.endswith(".yaml"):
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def pack(output):
    files = [
        ".gitignore", "AGENTS.md", "AI_INSTALL.md", "BOTS.md", "INSTALL.md", "README.md", "projects.md",
        "policies/strategies.md", "vendor/feishu-agent-bridge-0.8.8.tar.gz",
    ]
    # 只携带团队组件，不收集同目录中可能带有本机配置的个人脚本。
    files.extend(f"scripts/{name}.py" for name in (
        "doctor", "harness", "harness_state", "knowledge_sync", "maintenance", "monitoring",
        "permissions", "portable", "project_registry", "quality_gate", "validate"))
    files.extend(f"workflows/{name}.md" for name in (
        "coordination", "delivery", "harness-operations", "intake", "knowledge-maintenance",
        "quality-gates", "review"))
    files.extend(f"roles/{name}.md" for name in ("analyst", "coordinator", "executor", "verifier"))
    files.extend(f"schemas/{name}.schema.json" for name in ("quality-gate", "task-input", "task-result"))
    files.extend(f"evaluations/test_{name}.py" for name in (
        "harness", "knowledge_sync", "monitoring", "permissions", "quality_gate", "schemas"))
    configs = empty_config()
    configs["policies/qmd.json"] = {
        "version": 2, "qmd": {"version": "2.9.0", "executable": ""}, "projects": [],
        "knowledge": {"root": "~/knowledge", "config": "~/.config/qmd/index.yml",
                      "database": "~/.cache/qmd/index.sqlite", "config_sha256": "",
                      "shared_collection": "knowledge-shared"},
    }
    schedule = "schedules/local.orca.harness-maintenance.plist"
    template = {"Label": "local.orca.harness-maintenance", "StartInterval": 900,
                "ProcessType": "Background", "Umask": 63, "RunAtLoad": True}
    prefix = "orca-dev-team/"
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as package:
        for name in files:
            path = ROOT / name
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"打包文件缺失或为链接：{name}")
            package.write(path, prefix + name)
        for name, data in configs.items():
            package.writestr(prefix + name, encode(name, data))
        package.writestr(prefix + schedule, plistlib.dumps(template))
        package.writestr(prefix + "workflows/release.md",
                         "# 生产发布未接入\n\n本副本没有生产仓库、审批人或发布目标。禁止触发生产发布。"
                         "如需接入，先按[入站授权](intake.md)另行核准并配置本团队发布流程。\n")
    return {"archive": str(output), "projects": [], "dispatch_enabled": False}


def discover():
    if sys.platform != "darwin":
        raise ValueError("本机发现仅支持 macOS")
    repos = [{"id": r["id"], "path": r["path"]} for r in orca("repo", "list")["repos"]
             if r.get("kind") == "git" and r.get("path") and Path(r["path"]).is_absolute()]
    agents = {a["id"]: {"default_agent": bool(a.get("default")), "models": {}}
              for a in orca("agent", "installed")["agents"]}
    warnings = []
    if agents:
        try:
            for entry in orca("agent", "models"):
                if entry["agent"] in agents:
                    agents[entry["agent"]]["models"] = {
                        m["id"]: [e["value"] for e in m.get("efforts") or []] for m in entry["models"]
                    }
        except (ValueError, subprocess.TimeoutExpired):
            warnings.append("无法列出模型，不能指定未核实的模型或强度")
    return {"repos": repos, "agents": agents, "warnings": warnings}


def select_route(agent, model, effort, agents):
    if agent not in agents:
        raise ValueError(f"本机没有 Agent：{agent}")
    models = agents[agent]["models"]
    if model != "default" and model not in models:
        raise ValueError(f"{agent} 未列出模型 {model}")
    if effort != "default" and (model == "default" or effort not in models[model]):
        raise ValueError(f"{agent}/{model} 未列出强度 {effort}")
    return {"scenario": "已授权的本机任务", "agent": agent, "model_id": model, "effort": effort}


def configure(args, inventory):
    config = empty_config()
    routes = config["models.yaml"]["routes"]
    policy = config["policies/harness.json"]
    roles = {}
    overrides = {}
    for role, agent, model, effort in args.route:
        if role not in ROLE_LIMITS or role in overrides:
            raise ValueError(f"角色无效或重复：{role}")
        overrides[role] = (agent, model, effort)
    for role, (types, mode) in ROLE_LIMITS.items():
        choice = overrides.get(role, (args.agent, args.model, args.effort))
        route = select_route(*choice, inventory["agents"])
        if route["model_id"] == "default":
            inventory["warnings"].append(f"{role} 沿用 {route['agent']} 默认值，需另核模型、强度和启动能力")
        routes[role] = [route]
        if role != "Executor" or args.development:
            roles[role] = {"task_types": sorted(types - {"merge"}), "authorization_modes": [mode],
                           "environments": ["local"], "agents": [route["agent"]]}
    projects = config["projects.json"]["projects"]
    bases = {}
    for project, uid, branch in args.repo:
        if not SLUG.fullmatch(project) or project in projects or not REPO_ID.fullmatch(uid):
            raise ValueError(f"项目 ID 重复、格式错误或 Repo UUID 非法：{project}")
        matches = [r for r in inventory["repos"] if r["id"] == uid]
        if len(matches) != 1:
            raise ValueError(f"找不到唯一的本机 Git 仓库：{uid}")
        path = Path(matches[0]["path"]).resolve(strict=True)
        if path == ROOT or sum(Path(r["path"]).resolve() == path for r in inventory["repos"]) != 1:
            raise ValueError(f"团队目录或重复仓库路径：{path}")
        bases[project] = baseline(path, branch)
        repo = {"name": project, "path": str(path), "default_baseline_branch": branch}
        projects[project] = {"title": project, "qmd_collection": project, "default_baseline_branch": branch,
                             "repositories": {uid: repo}}
        policy["projects"][project] = {"project": project, "repositories": [uid], "roles": roles}
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "projects.json"
        path.write_text(encode(path.name, config[path.name]), encoding="utf-8")
        read_registry(path)
    if args.apply:
        apply_config(config)
    return {"applied": args.apply, "config": config, "baselines": bases, "warnings": inventory["warnings"]}


def apply_config(config):
    # 只接受原始空包，保留现有环境和审批。所有文件写好后才替换，派单开关始终关闭。
    original = {name: encode(name, data) for name, data in empty_config().items()}
    lock = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name, contents in original.items():
            path = ROOT / name
            if path.resolve() != path or path.read_text(encoding="utf-8") != contents:
                raise ValueError("仅允许初始化未修改的空白包，已有环境按手册增量配置")
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            staged = Path(directory)
            for name, data in config.items():
                (staged / Path(name).name).write_text(encode(name, data), encoding="utf-8")
            changed = []
            try:
                for name in config:
                    os.replace(staged / Path(name).name, ROOT / name)
                    changed.append(name)
            except OSError:
                for name in changed:
                    (ROOT / name).write_text(original[name], encoding="utf-8")
                raise
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("pack", help="生成新 ZIP，排除本机项目、模型、发布目标和运行记录").add_argument("output", type=Path)
    actions.add_parser("discover", help="只读列出本机 Orca 的 Git 仓库、Agent 和模型")
    setup = actions.add_parser("configure", help="默认预览，按明确选择初始化空白副本")
    setup.add_argument("--repo", nargs=3, action="append", required=True, metavar=("PROJECT", "UUID", "BRANCH"))
    setup.add_argument("--agent", required=True)
    setup.add_argument("--model", required=True, help="完整模型 ID，或已单独核实的 default")
    setup.add_argument("--effort", default="default")
    setup.add_argument("--route", nargs=4, action="append", default=[], metavar=("ROLE", "AGENT", "MODEL", "EFFORT"))
    setup.add_argument("--development", action="store_true", help="已获开发授权时加入 Executor，不含合并")
    setup.add_argument("--apply", action="store_true", help="仅写入未修改的空白副本")
    args = parser.parse_args()
    try:
        if args.command == "pack":
            result = pack(args.output)
        else:
            result = discover()
            if args.command == "configure":
                result = configure(args, result)
    except (ValueError, OSError, KeyError, TypeError, MaintenanceError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
