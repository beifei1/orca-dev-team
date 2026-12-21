"""校验协调器派单授权，并隔离质量门禁启动的本地构建和测试子进程。

作者：wangzhichao
创建日期：2026-12-08
"""

from collections.abc import Mapping
import os
from pathlib import Path
import stat
import subprocess
import sys


ROLE_LIMITS = {
    "Analyst": ({"analysis", "design", "investigation"}, "read_only"),
    "Executor": ({"implementation", "fix", "merge"}, "authorized_write"),
    "Verifier": ({"design_review", "plan_review", "code_review", "test"}, "read_only"),
}
SEATBELT = Path("/usr/bin/sandbox-exec")
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
SYSTEM_READ = (
    "/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/share",
    "/System/Library", "/private/var/db/dyld", "/private/var/db/timezone",
)
SYSTEM_SYSCTLS = (
    "hw.activecpu", "hw.availcpu", "hw.cachelinesize", "hw.cputype", "hw.logicalcpu",
    "hw.logicalcpu_max", "hw.machine", "hw.memsize", "hw.model", "hw.ncpu", "hw.pagesize",
    "hw.pagesize_compat", "hw.physicalcpu", "hw.physicalcpu_max", "kern.hostname", "kern.osrelease",
    "kern.osvariant_status", "kern.ostype", "kern.osversion", "kern.version",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identifiers(items, label):
    require(items is not None and not isinstance(items, (str, bytes)), f"{label}必须明确列出")
    try:
        entries = tuple(items)
    except TypeError as exc:
        raise ValueError(f"{label}必须明确列出") from exc
    require(all(isinstance(item, str) and item and item.strip() == item for item in entries),
            f"{label}有空值或非字符串")
    require(len(entries) == len(set(entries)), f"{label}有重复值")
    return set(entries)


def assert_admission(policy, spec, launch_agent, repository_ids, *, environment="local"):
    """校验待派 Task、实际 Repo ID 和启动参数的授权交集。"""
    require(isinstance(policy, Mapping) and isinstance(spec, Mapping), "缺少结构化项目授权或 Task")
    project = spec.get("project")
    require(isinstance(project, str) and project and policy.get("project") == project,
            "Task 项目与项目授权不一致")

    role_name = spec.get("role")
    require(isinstance(role_name, str) and role_name in ROLE_LIMITS, "Task 角色未获授权")
    roles = policy.get("roles")
    require(isinstance(roles, Mapping) and isinstance(roles.get(role_name), Mapping),
            f"项目未配置角色授权：{role_name}")
    role = roles[role_name]
    role_tasks, role_mode = ROLE_LIMITS[role_name]
    task_type = spec.get("task_type")
    require(isinstance(task_type, str) and task_type in role_tasks
            and task_type in identifiers(role.get("task_types"), "任务类型白名单"),
            f"{role_name} 未获准执行该任务类型")
    authorization = spec.get("authorization")
    require(isinstance(authorization, Mapping) and authorization.get("mode") == role_mode
            and role_mode in identifiers(role.get("authorization_modes"), "授权模式白名单"),
            f"{role_name} 的任务授权模式不适用")
    scope = authorization.get("scope")
    require(isinstance(scope, list) and scope and all(isinstance(item, str) and item.strip() for item in scope),
            "Task 缺少授权范围说明")
    require(isinstance(launch_agent, str)
            and launch_agent in identifiers(role.get("agents"), "Agent 白名单"),
            f"{role_name} 未获准使用该 Agent")
    require(isinstance(environment, str)
            and environment in identifiers(role.get("environments"), "执行环境白名单"),
            f"{role_name} 未获准使用该执行环境")

    repositories = spec.get("repositories", [])
    require(isinstance(repositories, list) and all(isinstance(repo, Mapping) for repo in repositories),
            "Task repositories 必须是仓库记录列表")
    declared = identifiers((repo.get("repo_id") for repo in repositories), "Task Repo ID")
    resolved = identifiers(repository_ids, "实际 Repo ID")
    require(declared == resolved, "Task 仓库与实际解析的仓库不一致")
    require(declared or task_type not in {"implementation", "fix", "code_review", "test", "merge"},
            "该任务类型必须指定仓库")
    require(declared <= identifiers(policy.get("repositories"), "项目 Repo ID 白名单"),
            "Task 含未列入项目白名单的仓库")


def existing_path(value, label):
    try:
        path = Path(value)
        require(path.is_absolute(), f"{label}必须使用绝对路径：{path}")
        return path.resolve(strict=True)
    except (OSError, RuntimeError, TypeError) as exc:
        raise ValueError(f"{label}不存在或无法解析：{value!r}") from exc


def contains_path(parent, child):
    return any(parent.samefile(part) for part in (child, *child.parents))


def sandbox_command(argv, reads, writes, denied_paths, *, allow_loopback=False):
    # 只把路径作为 Seatbelt 参数传递，避免把路径拼进规则源码。
    rules = [
        "(version 1)", "(deny default)", '(import "dyld-support.sb")',
        "(deny network*)", "(deny mach-lookup ipc-posix-shm* sysctl-read)",
        "(allow process-exec process-fork)", "(allow process-info* signal (target self))",
        "(allow sysctl-read (sysctl-name " + " ".join(f'"{name}"' for name in SYSTEM_SYSCTLS) + "))",
        '(allow file-read* (literal "/dev/null") (literal "/dev/zero") (literal "/dev/urandom")'
        ' (literal "/private/var/select/sh"))',
        '(allow file-write-data (literal "/dev/null"))',
        '(allow file-read-metadata (literal "/tmp") (literal "/var") (literal "/dev"))',
        *(f'(allow file-read* file-map-executable (subpath "{path}"))' for path in SYSTEM_READ),
    ]
    if allow_loopback:
        rules.extend((
            '(allow network-bind (local ip "localhost:*"))',
            '(allow network-inbound (local ip "localhost:*"))',
            '(allow network-outbound (remote ip "localhost:*"))',
        ))
    settings = []
    ancestors = sorted({parent for path in reads for parent in Path(path).parents}, key=str)
    for path in ancestors:
        key = f"path_{len(settings) // 2}"
        settings.extend(("-D", f"{key}={path}"))
        rules.append(f'(allow file-read-metadata (literal (param "{key}")))')
    for paths, operations in (
        (reads, "allow file-read* file-map-executable"),
        (writes, "allow file-write*"),
        (denied_paths, "deny file-read* file-map-executable file-write*"),
    ):
        for path in paths:
            key = f"path_{len(settings) // 2}"
            settings.extend(("-D", f"{key}={path}"))
            rules.append(f'({operations} (subpath (param "{key}")))')
    return [str(SEATBELT), *settings, "-p", "\n".join(rules), "--", *argv]


def contain_command(argv, checkout, scratch, readable_paths=(), *, writable_paths=(), prepared_outputs=False, allow_loopback=False):
    """返回限权 argv 与完整环境。

    调用方关闭继承描述符并隔离标准输入，只复用同一次运行前一步生成的输出。
    """
    require(type(allow_loopback) is bool, "allow_loopback 必须为布尔值")
    require(sys.platform == "darwin" and SEATBELT.is_file() and os.access(SEATBELT, os.X_OK),
            "本机缺少 macOS Seatbelt，已拒绝启动构建或测试")
    require(isinstance(argv, (list, tuple)) and argv and argv[0]
            and all(isinstance(arg, str) and "\0" not in arg for arg in argv),
            "构建或测试命令必须是 argv 字符串列表")
    checkout = existing_path(checkout, "候选工作区")
    scratch = existing_path(scratch, "临时目录")
    require(checkout.is_dir() and checkout != Path(checkout.anchor), "候选工作区必须是独立目录")
    require(scratch.is_dir() and not contains_path(checkout, scratch) and not contains_path(scratch, checkout),
            "临时目录必须独立于候选工作区")
    scratch_stat = scratch.stat()
    require(scratch_stat.st_uid == os.geteuid() and stat.S_IMODE(scratch_stat.st_mode) & 0o077 == 0
            and not any(scratch.iterdir()), "临时目录必须为空且仅当前用户可访问")

    reads = [checkout, scratch]
    home = Path.home().resolve()
    for raw in readable_paths:
        path = existing_path(raw, "额外只读路径")
        require(not any(contains_path(path, user_root) for user_root in (home, Path("/Users"))),
                f"额外只读授权必须限定到工具或依赖路径：{path}")
        reads.append(path)

    writes = [scratch]
    for raw in writable_paths:
        lexical_path = Path(raw)
        path = existing_path(raw, "构建输出目录")
        require(path != checkout and path.is_relative_to(checkout)
                and lexical_path == path and path.is_dir() and (prepared_outputs or not any(path.iterdir()))
                and ".git" not in {part.casefold() for part in path.relative_to(checkout).parts},
                f"构建输出须为候选工作区内经批准、无符号链接的空目录或本次已准备的输出：{path}")
        writes.append(path)
    # 工作区只读许可不覆盖版本控制元数据。额外依赖仅来自协调器配置。
    denied_paths = [checkout / ".git"]
    env = {
        "PATH": SYSTEM_PATH,
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "XDG_CONFIG_HOME": str(scratch / "config"),
        "XDG_CACHE_HOME": str(scratch / "cache"),
        "XDG_DATA_HOME": str(scratch / "data"),
        "LANG": "C",
        "LC_ALL": "C",
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    probe = sandbox_command(["/usr/bin/true"], reads, writes, denied_paths, allow_loopback=allow_loopback)
    try:
        result = subprocess.run(probe, cwd=checkout, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, close_fds=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"无法应用 macOS Seatbelt：{exc}") from exc
    require(result.returncode == 0,
            f"无法应用 macOS Seatbelt（{result.returncode}）：{os.fsdecode(result.stderr).strip()}")
    return sandbox_command(argv, reads, writes, denied_paths, allow_loopback=allow_loopback), env
