# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema==4.26.0"]
# ///
"""核验候选版本与质量回执，合格后通过 Orca 启动本地待派 Task。

作者：wangzhichao
创建日期：2026-12-08
"""

import argparse
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile

from harness import (get_target, launch, orca_command, orca_read, project_policy, read_policy, record_index,
                     require_current_run, require_local_dispatch, task_rows)
from harness_state import DEFAULT_STATE, connect
from permissions import contain_command
from validate import (InvalidData, check, check_compact_spec, load_validators, native_field,
                      parse_json, read_json, task_spec, worker_result)


VERIFY_TYPES = {"code_review", "test"}
PRODUCER_TYPES = {"implementation", "fix"}
GIT_ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def require(condition, message):
    if not condition:
        raise InvalidData(message)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("check", help="执行质量门禁并输出候选核验记录")
    start = modes.add_parser("start", help="通过质量门禁后启动现有的本地 Orca Task")
    start.add_argument("--agent", required=True)
    start.add_argument("--model")
    start.add_argument("--effort")
    start.add_argument("--item", type=int)
    start.add_argument("--retry-of")
    start.add_argument("--keep-open", action="store_true")
    for mode in (modes.choices["check"], start):
        mode.add_argument("--plan", required=True, help="Coordinator 保存的门禁配置 JSON")
    return parser.parse_args()


def version(repo):
    return repo["source_ref"], repo["base_sha"].lower(), repo["candidate_sha"].lower()


def repos_by_id(spec):
    repos = spec["repositories"]
    by_id = {repo["repo_id"]: repo for repo in repos}
    require(len(repos) == len(by_id), "Task 或回执包含重复 Repo ID")
    return by_id


def require_same_versions(actual, expected, label):
    for repo_id, repo in actual.items():
        require(repo_id in expected and version(repo) == version(expected[repo_id]),
                f"{label} 的仓库、来源 ref、基线或候选不匹配：{repo_id}")


def settled_report(orca, run_id, task, inbox, validators):
    spec_validator, result_validator = validators
    spec = task_spec(task)
    check(spec, spec_validator, "上游 Task spec")
    check_compact_spec(spec)
    settlement = parse_json(native_field(task, "result", "已结算 Task"), "Task /result")
    message_id = native_field(settlement, "messageId", "Task /result")
    require(isinstance(message_id, str) and message_id in inbox, f"找不到原生结算消息 {message_id!r}")
    mail = inbox[message_id]
    report = worker_result(mail, spec)
    check(report, result_validator, "worker_done")
    require(task["status"] == "completed" and task["run_id"] == report["run_id"] == run_id
            and task["id"] == report["taskId"] and report["execution_status"] == "succeeded"
            and settlement.get("provenance") == "worker_report"
            and settlement.get("outcome") == "succeeded" and settlement.get("body") == mail["body"],
            f"Task 未成功结算或回执与 Orca 结算记录不一致：{task['id']}")
    dispatch = orca_read(orca, "orchestration", "dispatch-show", "--task", task["id"], "--full")
    dispatch = native_field(dispatch, "dispatch", "Orca Dispatch")
    expected = {"id": report["dispatchId"], "task_id": task["id"], "run_id": run_id, "status": "completed"}
    require(isinstance(dispatch, dict) and all(dispatch.get(k) == v for k, v in expected.items()),
            f"回执与 Orca 当前 Dispatch 不一致：{task['id']}")
    return spec, report["body"], message_id


def check_evidence(orca, plan, tasks, target, validators, delivery_check, required, require_joint_test):
    run_id = plan["run_id"]
    data = orca_read(orca, "orchestration", "inbox", "--terminal", f"run:{run_id}", "--full", "--limit", "500")
    inbox = record_index(native_field(data, "messages", "Orca inbox"), "Orca 消息")
    coverage = {kind: set() for kind in VERIFY_TYPES | {"producer"}}
    joint_test = False
    merge_targets = repos_by_id(target) if target["task_type"] == "merge" else {}
    receipts = []
    for task_id in plan["evidence_tasks"]:
        require(task_id in tasks and (delivery_check or task_id != plan["task_id"]), f"没有该上游 Task：{task_id}")
        spec, body, message_id = settled_report(orca, run_id, tasks[task_id], inbox, validators)
        kind = spec["task_type"]
        require(kind in PRODUCER_TYPES | VERIFY_TYPES and spec["project"] == target["project"],
                f"回执任务类型或项目不适用：{task_id}")
        require(body.get("revision_id") == spec.get("revision_id") == target.get("revision_id"),
                f"回执与上下游的 revision_id 不一致：{task_id}")
        if kind in VERIFY_TYPES:
            require(body["verdict"] == "PASS", f"上游 {kind} {task_id} 的业务结论为 {body['verdict']}")
        actual = repos_by_id(body)
        planned = repos_by_id(spec)
        require(actual.keys() == planned.keys(), f"上游回执的仓库集合与其 Task 不一致：{task_id}")
        require_same_versions(actual, plan["repositories"], f"回执 {task_id}")
        if kind in VERIFY_TYPES:
            require_same_versions(actual, planned, f"上游验证 Task {task_id}")
            coverage[kind].update(actual)
            if kind == "test" and actual.keys() == plan["repositories"].keys():
                joint_test = True
        else:
            if delivery_check and spec.get("level") == "L3":
                required.add("code_review")
            for repo_id, repo in actual.items():
                before = planned[repo_id]
                require((repo["source_ref"], repo["base_sha"].lower())
                        == (before["source_ref"], before["base_sha"].lower()),
                        f"实现回执的基线与原 Task 不一致：{repo_id}")
                if before.get("workspace_mode") == "existing":
                    require(repo["worktree_id"] == before["worktree_id"] and repo["task_branch"] == before["task_branch"],
                            f"实现回执的 Worktree 与原 Task 不一致：{repo_id}")
                if repo_id in merge_targets:
                    require(repo["worktree_id"] == merge_targets[repo_id]["worktree_id"]
                            and repo["task_branch"] == merge_targets[repo_id]["task_branch"],
                            f"合并 Task 的候选 Worktree 与实现回执不一致：{repo_id}")
            coverage["producer"].update(actual)
        receipts.append(message_id)
    for kind in ("producer", *sorted(required)):
        missing = plan["repositories"].keys() - coverage[kind]
        require(not missing, f"缺少 {kind} 的同候选证据：{', '.join(sorted(missing))}")
    require(not require_joint_test or joint_test, "缺少覆盖完整候选组合的联调 PASS")
    return receipts


def require_candidate_set(orca, tasks, target, planned):
    for task in tasks.values():
        if task["status"] in {"cancelled", "canceled", "abandoned"}:
            continue
        try:
            spec = task_spec(task)
        except InvalidData:
            raw = task.get("spec")
            if (task["status"] != "completed" or not isinstance(raw, str)
                    or not raw.strip() or raw.lstrip().startswith(("{", "["))):
                raise
            # Orca 原生 follow-up 以纯文本保存补正指令，原结构化 Task 仍参与仓库集合核验。
            data = orca_read(orca, "orchestration", "dispatch-show", "--task", task["id"], "--full")
            dispatch = native_field(data, "dispatch", "Orca Dispatch")
            require(dispatch.get("task_id") == task["id"] and dispatch.get("run_id") == task["run_id"]
                    and dispatch.get("status") == "completed" and dispatch.get("follow_up_of_dispatch_id"),
                    f"非结构化 Task 缺少已结算的原生 follow-up 证据：{task['id']}")
            parent_id = dispatch["follow_up_of_dispatch_id"]
            parent = orca_read(orca, "orchestration", "worker-show", "--dispatch", parent_id, "--full")
            parent = native_field(parent, "dispatch", "Orca 原始 Dispatch")
            original = tasks.get(parent.get("taskId"))
            require(parent.get("id") == parent_id and parent.get("runId") == task["run_id"]
                    and parent.get("status") == "completed" and original is not None
                    and original["run_id"] == task["run_id"] and original["status"] == "completed"
                    and isinstance(task_spec(original), dict),
                    f"非结构化 follow-up 缺少同 Run 的原结构化 Task：{task['id']}")
            continue
        require(isinstance(spec, dict), f"Orca Task /spec 必须为 JSON 对象：{task['id']}")
        if (spec.get("task_type") in PRODUCER_TYPES and spec.get("project") == target["project"]
                and spec.get("revision_id") == target.get("revision_id")):
            missing = repos_by_id(spec).keys() - planned
            require(not missing, f"缺少当前 Run 的候选仓库：{', '.join(sorted(missing))}")


def git(path, *args):
    result = subprocess.run(
        ["git", "--no-optional-locks", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(path), *args],
        capture_output=True, env=GIT_ENV, timeout=30,
    )
    require(result.returncode == 0,
            f"{path} 的 Git {args[0]} 失败：{os.fsdecode(result.stderr).strip() or '条件未满足'}")
    return result.stdout


def load_worktree(orca, worktree_id):
    data = orca_read(orca, "worktree", "show", "--worktree", f"id:{worktree_id}")
    worktree = native_field(data, "worktree", "Orca Worktree")
    require(native_field(worktree, "id", "Orca Worktree") == worktree_id, f"Worktree ID 未解析到原值：{worktree_id}")
    path = Path(native_field(worktree, "path", "Orca Worktree"))
    require(path.is_absolute() and path.is_dir()
            and Path(os.fsdecode(git(path, "rev-parse", "--show-toplevel")).rstrip("\n")).resolve() == path.resolve(),
            f"不是 Git 仓库工作区根目录：{path}")
    return worktree["repoId"], path


def check_head(path, expected):
    head = git(path, "rev-parse", "--verify", "HEAD").decode("ascii").strip().lower()
    require(head == expected.lower(), f"{path} 的 HEAD 不符，预期 {expected}，实际 {head}")
    require(not git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"),
            f"工作区存在暂存、未提交或未跟踪文件：{path}")


def path_matches(path, rule):
    return path.startswith(rule) if rule.endswith("/") else path == rule


def check_paths(path, repo, policy_protected=()):
    protected_paths = (*repo["protected_paths"], *policy_protected)
    for key in ("allowed_paths", "protected_paths", "approved_paths"):
        for rule in protected_paths if key == "protected_paths" else repo[key]:
            parts = rule.removesuffix("/").split("/")
            require(all(part not in ("", ".", "..") for part in parts)
                    and not any(char in rule for char in "\\*?[]\0"),
                    f"{key} 必须填写具体的仓根相对路径：{rule!r}")
    base = repo["base_sha"].lower()
    candidate = repo["candidate_sha"].lower()
    git(path, "merge-base", "--is-ancestor", base, candidate)
    changed = git(path, "diff", "--no-ext-diff", "--no-renames", "--ignore-submodules=none",
                  "--name-only", "-z", base, candidate, "--")
    has_protected_change = False
    for name in filter(None, os.fsdecode(changed).split("\0")):
        require(any(path_matches(name, rule) for rule in repo["allowed_paths"]), f"变更超出白名单：{path} {name!r}")
        protected = name.lower().endswith(".sql") or any(path_matches(name, rule) for rule in protected_paths)
        require(not protected or any(path_matches(name, rule) for rule in repo["approved_paths"]),
                f"SQL 或受保护路径缺少事前批准：{path} {name!r}")
        has_protected_change |= protected
    return has_protected_change


def run_check(path, repo_id, name, argv, timeout, profile):
    print(f"[{repo_id}] {name}: {json.dumps(argv, ensure_ascii=False)}", file=sys.stderr, flush=True)
    outputs = tuple(path.resolve() / value for value in profile.get("output_paths", []))
    for output in outputs:
        require(output.is_relative_to(path.resolve()) and ".." not in output.relative_to(path.resolve()).parts,
                f"构建输出路径超出候选工作区：{output}")
    with tempfile.TemporaryDirectory(prefix="orca-gate-") as scratch:
        command, env = contain_command(argv, path, scratch, profile.get("readable_paths", []),
                                       writable_paths=outputs, prepared_outputs=name == "test",
                                       allow_loopback=bool(profile.get("allow_loopback", False)))
        with subprocess.Popen(command, cwd=path, env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr,
                              close_fds=True, start_new_session=True) as job:
            try:
                status = job.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                try:
                    os.killpg(job.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                job.wait()
                raise
    require(status == 0, f"[{repo_id}] {name} 退出码 {status}")


def check_dispatch_target(orca, plan, target):
    repo_id, path = load_worktree(orca, plan["dispatch_worktree"])
    repos = repos_by_id(target)
    require(repo_id in repos, f"派单 Worktree 不在目标 Task 仓库范围内：{repo_id}")
    repo = repos[repo_id]
    if target["task_type"] == "merge":
        require(len(repos) == 1, "合并按获批顺序逐仓建立 Task")
        branch = git(path, "symbolic-ref", "--quiet", "HEAD").decode("utf-8").strip()
        expected = "refs/heads/" + repo["target_branch"].removeprefix("refs/heads/")
        require(branch == expected, f"合并目标分支不符：{branch}，预期 {expected}")
        check_head(path, repo["target_head_sha"])
        git(path, "merge-base", "--is-ancestor", repo["target_head_sha"].lower(), repo["candidate_sha"].lower())
    else:
        check_head(path, repo["candidate_sha"])


def check_ready(orca, task):
    ready = task_rows(orca, task["run_id"], "--ready").get(task["id"])
    require(ready is not None and ready["run_id"] == task["run_id"] and ready["spec"] == task["spec"],
            f"目标 Task 未就绪、有原生 Gate 阻塞或 spec 已变化：{task['id']}")


def qualify(orca, plan, spec_validator, result_validator, mode, policy):
    run_id = plan["run_id"]
    task_id = plan["task_id"]
    tasks = task_rows(orca, run_id)
    require(task_id in tasks, f"找不到目标 Task：{task_id}")
    target = task_spec(tasks[task_id])
    check(target, spec_validator, "下游 Task spec")
    check_compact_spec(target)
    authorized = project_policy(policy, target["project"])
    require(plan["repositories"].keys() <= set(authorized["repositories"]), "候选仓库超出项目权限配置")
    require(tasks[task_id]["run_id"] == run_id, f"目标 Task 不在指定 Run：{task_id}")
    delivery_check = mode == "check" and target["task_type"] in PRODUCER_TYPES
    if delivery_check:
        require(task_id in plan["evidence_tasks"], "直接验收须将目标实现或修复 Task 纳入证据")
    else:
        require(target["task_type"] in VERIFY_TYPES | {"merge"} and "dispatch_worktree" in plan,
                "派单检查需要代码评审、独立测试或合并 Task，以及 dispatch_worktree")
        require_same_versions(repos_by_id(target), plan["repositories"], "下游 Task")
        if target["task_type"] in VERIFY_TYPES:
            require(not plan["required_verification"] and not plan.get("require_joint_test"),
                    "启动 Verifier 时不预先要求独立验证或联调回执")
        check_ready(orca, tasks[task_id])
        check_dispatch_target(orca, plan, target)
    merging = target["task_type"] == "merge"
    final_gate = delivery_check or merging
    required = set(plan["required_verification"])
    require_joint_test = bool(plan.get("require_joint_test"))
    if final_gate:
        require_candidate_set(orca, tasks, target, plan["repositories"].keys())
        require_joint_test |= len(plan["repositories"]) > 1
    paths = {}
    protected_change = False
    for repo_id, repo in plan["repositories"].items():
        actual_repo, path = load_worktree(orca, repo["check_worktree"])
        require(actual_repo == repo_id, f"门禁 Worktree 的 Repo ID 不符：{actual_repo}，预期 {repo_id}")
        check_head(path, repo["candidate_sha"])
        profile = policy["validation"].get(repo_id, {})
        protected_change |= check_paths(path, repo, profile.get("protected_paths", ()))
        paths[repo_id] = path
    if final_gate:
        if merging or protected_change or target.get("revision_id"):
            required.add("code_review")
        if require_joint_test:
            required.add("test")
    receipts = check_evidence(orca, plan, tasks, target, (spec_validator, result_validator), delivery_check,
                              required, require_joint_test)
    for repo_id, repo in plan["repositories"].items():
        commands = policy["validation"].get(repo_id, {}).get("commands")
        require(not merging or commands, f"合并候选缺少登记的构建与测试命令：{repo_id}")
        require(commands is None or {name: repo[name] for name in ("build", "test")} in commands,
                f"构建或测试命令不在项目验证配置中：{repo_id}")
    for repo_id, path in paths.items():
        repo = plan["repositories"][repo_id]
        check_head(path, repo["candidate_sha"])
        for name in ("build", "test"):
            run_check(path, repo_id, name, repo[name], repo.get("timeout_seconds", 900),
                      policy["validation"].get(repo_id, {}))
            check_head(path, repo["candidate_sha"])
    for repo_id, path in paths.items():
        check_head(path, plan["repositories"][repo_id]["candidate_sha"])
    latest = task_rows(orca, run_id)
    if final_gate:
        require_candidate_set(orca, latest, target, plan["repositories"].keys())
    for upstream in plan["evidence_tasks"]:
        require(upstream in latest and all(latest[upstream][key] == tasks[upstream][key]
                                           for key in ("status", "spec", "result")),
                f"运行核验期间上游 Task 发生变化：{upstream}")
    if not delivery_check:
        check_dispatch_target(orca, plan, target)
        check_ready(orca, tasks[task_id])
    report = {
        "quality_gate": "PASS", "run_id": run_id, "task_id": task_id,
        "receipts": receipts,
        "candidates": {repo_id: repo["candidate_sha"] for repo_id, repo in plan["repositories"].items()},
    }
    return report, target


def start_worker(orca, plan, args, target, spec_validator, policy):
    args.run, args.task = plan["run_id"], plan["task_id"]
    args.worktree_id, args.new_repo = plan["dispatch_worktree"], None
    require(get_target(orca, args.run, args.task, spec_validator, ready=True) == target,
            "质量核验后的目标 Task 发生变化")
    current_policy = read_policy()
    require_local_dispatch(current_policy)
    require(current_policy == policy, "质量核验期间团队策略发生变化，请重新核验")
    with connect(DEFAULT_STATE) as db:
        return launch(db, orca, args, target, current_policy, gated=True)


def main():
    args = parse_args()
    if args.mode == "start" and ((args.effort and not args.model) or (args.item is not None and args.item < 1)):
        print("启动参数无效：--effort 需要 --model，--item 必须为正整数。", file=sys.stderr)
        return 2
    try:
        from jsonschema.exceptions import SchemaError
        spec_validator, result_validator, plan_validator = load_validators("quality-gate")
    except ImportError:
        print("缺少 jsonschema，请用 uv run --script 运行门禁。", file=sys.stderr)
        return 2
    except (OSError, ValueError, SchemaError) as error:
        print(f"无法加载门禁 Schema：{error}", file=sys.stderr)
        return 2
    try:
        plan = read_json(args.plan)
        check(plan, plan_validator, "质量门禁配置")
        policy = read_policy()
        orca = orca_command()
        if args.mode == "start":
            require_local_dispatch(policy)
            require_current_run(orca, plan["run_id"])
        report, target = qualify(orca, plan, spec_validator, result_validator, args.mode, policy)
        print(json.dumps(report, ensure_ascii=False), file=sys.stderr if args.mode == "start" else sys.stdout, flush=True)
        if args.mode == "start":
            return start_worker(orca, plan, args, target, spec_validator, policy)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        print(f"BLOCKED：{error}。请核对本次 Task 和持久化派单状态。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
