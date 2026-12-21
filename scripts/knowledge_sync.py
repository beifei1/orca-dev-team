#!/usr/bin/env python3
"""知识库 Bot 的稳定 Git 快照、互斥、检查点及真实 QMD 索引工具。仅由 Bot/管理员显式调用。"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from project_registry import REGISTRY_PATH, read_registry
from validate import InvalidData


TEAM_ROOT = Path(__file__).resolve().parents[1]
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
DOC_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*\.md\Z")
STABLE_REF = re.compile(r"refs/remotes/origin/(?!HEAD\Z)[A-Za-z0-9][A-Za-z0-9._/-]*\Z")

class MaintenanceError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise MaintenanceError(message)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, ValueError):
        raise MaintenanceError(f"Invalid JSON: {path.name}") from None


def clean_environment():
    return {key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL") if key in os.environ}


def run_command(args, cwd, env, timeout, label, allowed=(0,)):
    try:
        result = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise MaintenanceError(f"{label} timed out") from None
    except OSError:
        raise MaintenanceError(f"Could not start {label}") from None
    require(result.returncode in allowed, f"{label} failed (exit {result.returncode})")
    return result


def git(repo, args, label, allowed=(0,)):
    env = clean_environment()
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0",
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    return run_command(["git", "--no-replace-objects", *args], repo, env, 20, label, allowed)


def valid_token(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def safe_doc_path(value):
    return (valid_token(value, DOC_PATH)
            and PurePosixPath(value).as_posix() == value
            and all(not part.startswith(".") for part in value.split("/")))


def read_policy(path, registry_path=REGISTRY_PATH):
    policy = read_json(path)
    require(isinstance(policy, dict) and type(policy.get("version")) is int and policy["version"] in (1, 2),
            "Invalid policy version")
    registry = read_registry(registry_path) if policy["version"] == 2 else None
    qmd = policy.get("qmd")
    require(isinstance(qmd, dict) and isinstance(qmd.get("executable"), str)
            and Path(qmd["executable"]).is_absolute()
            and valid_token(qmd.get("version"), re.compile(r"\d+\.\d+\.\d+\Z")), "Invalid QMD policy")
    projects = policy.get("projects")
    require(isinstance(projects, list) and projects, "Policy has no projects")
    project_ids, source_ids = set(), set()
    for project in projects:
        require(isinstance(project, dict) and valid_token(project.get("id"), SLUG), "Invalid project ID")
        project_id = project["id"]
        require(project_id not in project_ids, f"Duplicate project ID: {project_id}")
        project_ids.add(project_id)
        if registry is not None:
            require(project_id in registry and "title" not in project, f"Invalid registry reference: {project_id}")
            project["title"] = registry[project_id]["title"]
        for key in ("title", "context"):
            value = project.get(key)
            require(isinstance(value, str) and value.strip() and value.splitlines() == [value]
                    and not any(ord(char) < 32 for char in value), f"Invalid project {key}: {project_id}")
        sources = project.get("sources")
        require(isinstance(sources, list) and sources, f"No sources for {project_id}")
        for source in sources:
            require(isinstance(source, dict), "Invalid source record")
            if registry is not None:
                repo_id = source.pop("repo_id", None)
                registered = registry[project_id]["repositories"]
                require(isinstance(repo_id, str) and repo_id in registered and "id" not in source and "repo" not in source,
                        f"Invalid repository registry reference: {project_id}/{repo_id}")
                source.update(id=registered[repo_id]["name"], repo=registered[repo_id]["path"])
            require(valid_token(source.get("id"), SLUG), "Invalid source ID")
            source_id = source["id"]
            require(source_id not in source_ids, f"Duplicate source ID: {source_id}")
            source_ids.add(source_id)
            repo = source.get("repo")
            require(isinstance(repo, str) and (repo.startswith("~/") or Path(repo).is_absolute())
                    and "\x00" not in repo, f"Invalid repository path: {source_id}")
            require(valid_token(source.get("ref"), STABLE_REF) and valid_token(source.get("baseline"), OID),
                    f"Invalid stable ref or baseline: {source_id}")
            documents = source.get("documents")
            require(isinstance(documents, list) and all(safe_doc_path(doc) for doc in documents)
                    and len(documents) == len(set(documents)), f"Invalid document allowlist: {source_id}")
    return policy


def regular_path(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1,
            f"Unsafe managed file: {path.name}")
    return True


def safe_directory(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022,
            f"Unsafe managed directory: {path.name}")
    return True


def atomic_write(state, path, content):
    with tempfile.NamedTemporaryFile(dir=state, prefix=".write-", delete=False) as temporary:
        scratch = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(scratch, path)
        finally:
            scratch.unlink(missing_ok=True)


def stable_source(source, previous):
    name, ref, baseline = (source[key] for key in ("id", "ref", "baseline"))
    repo = Path(source["repo"]).expanduser().resolve()
    root = git(repo, ["rev-parse", "--show-toplevel"], f"Git repository {name}").stdout
    require(Path(os.fsdecode(root.rstrip(b"\n"))).resolve() == repo, f"Source path is not the Git root: {name}")
    git(repo, ["check-ref-format", ref], f"Git ref syntax for {name}")
    commit = git(repo, ["rev-parse", "--verify", ref + "^{commit}"], f"Stable ref for {name}").stdout.decode().strip()
    require(valid_token(commit, OID), f"Invalid Git commit: {name}")
    anchors = {baseline}
    if previous:
        require(previous["ref"] == ref and previous["repo"] == str(repo), f"Registered source changed identity: {name}")
        anchors.add(previous["commit"])
    for anchor in sorted(anchors - {commit}):
        result = git(repo, ["merge-base", "--is-ancestor", anchor, commit], f"Git ancestry for {name}", (0, 1))
        require(result.returncode == 0, f"Stable ref did not advance from its trusted commit: {name}")
    documents = {}
    for path in sorted(source["documents"]):
        entry = git(repo, ["ls-tree", "-z", commit, "--", ":(literal)" + path], f"Document tree for {name}").stdout
        if not entry:
            continue
        meta, _, entry_path = entry.partition(b"\t")
        mode, entry_type, blob = meta.decode().split()
        require(entry_path == path.encode() + b"\0" and mode in {"100644", "100755"}
                and entry_type == "blob" and valid_token(blob, OID), f"Allowlisted path is not a regular Git document: {name}/{path}")
        documents[path] = blob
    return {"repo": str(repo), "ref": ref, "commit": commit, "documents": documents}




def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def settings(policy):
    k = policy.get("knowledge", {})
    root = Path(k["root"]).expanduser()
    config = Path(k["config"]).expanduser()
    db = Path(k["database"]).expanduser()
    require(all(p.is_absolute() and p.resolve() == p for p in (root, config, db)),
            "Knowledge/QMD paths must be canonical and symlink-free")
    require(root.is_dir() and config.is_file() and config.name == "index.yml", "Knowledge root or QMD index.yml missing")
    require(hashlib.sha256(config.read_bytes()).hexdigest() == k["config_sha256"],
            "QMD config changed; administrator must review and update policy fingerprint")
    require(db.name == "index.sqlite", "Only the registered business index is allowed")
    return root, config, db


def project_folder(root, project_id):
    p = root / "projects" / project_id
    require(p.is_dir() and p.resolve() == p, f"Unsafe/missing project directory: {project_id}")
    return p


def documents_at(folder, recursive=True):
    out = {}
    for p in sorted(folder.rglob("*.md") if recursive else folder.glob("*.md")):
        require(p.resolve() == p and p.is_file() and not p.is_symlink(), f"Unsafe knowledge document: {p.name}")
        out[p.relative_to(folder).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def all_documents(root, projects):
    return {**{f"projects/{p['id']}/{path}": digest for p in projects
               for path, digest in documents_at(project_folder(root, p['id'])).items()},
            **documents_at(root, recursive=False)}


def load_state(path):
    if not path.exists():
        return {"version": 1, "projects": {}, "pending": None, "index_files": None}
    require(regular_path(path), "Unsafe state file")
    data = read_json(path)
    require(isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("projects"), dict)
            and (data.get("pending") is None or isinstance(data["pending"], dict)), "Invalid knowledge sync state")
    return data


def snapshot(project, prior, root):
    sources = {}
    old = prior.get("sources", {}) if prior else {}
    for s in project["sources"]:
        name = s["id"]
        record = stable_source(s, old.get(name))
        record["baseline"] = s["baseline"]
        record["whitelist"] = s["documents"]
        record["missing_documents"] = sorted(set(s["documents"]) - set(record["documents"]))
        sources[name] = record
    require(not (old.keys() - sources.keys()), "Registered source removed: administrator must review checkpoint")
    return {"sources": sources, "documents": documents_at(project_folder(root, project["id"]))}


def summarize_changes(snapshot_now, prior):
    result = []
    old = prior.get("sources", {}) if prior else {}
    for name, record in snapshot_now["sources"].items():
        previous = old.get(name, {})
        if previous == record:
            continue
        before = previous.get("commit", record["baseline"])
        after = record["commit"]
        repo = Path(record["repo"])
        changed = []
        if before != after:
            raw = git(repo, ["diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", before, after, "--"],
                      f"Stable diff for {name}").stdout
            changed = [os.fsdecode(p) for p in raw.split(b"\0") if p]
        result.append({"source": name, "from": before, "to": after, "repo": record["repo"],
                       "ref": record["ref"], "whitelist": record["whitelist"], "objects": record["documents"],
                       "missing_documents": record["missing_documents"], "changed_count": len(changed),
                       "changed_paths": changed[:200], "paths_truncated": len(changed) > 200,
                       "initial_review": name not in old})
    return result


def index_health(db, registry, root):
    if not db.is_file():
        return False
    try:
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=10) as conn:
            for project_id, collection in registry.items():
                folder = project_folder(root, project_id) if project_id != "_shared" else root
                expected = documents_at(folder, project_id != "_shared")
                rows = conn.execute(
                    "SELECT d.path, d.hash, COUNT(DISTINCT v.seq), MAX(v.total_chunks) "
                    "FROM documents d LEFT JOIN content_vectors v ON v.hash=d.hash "
                    "WHERE d.active=1 AND d.collection=? GROUP BY d.path,d.hash", (collection,)).fetchall()
                if len(rows) != len(expected) or any(expected.get(path) != digest or total is None
                    or total <= 0 or actual != total for path, digest, actual, total in rows):
                    return False
            return True
    except sqlite3.Error:
        return False


def refresh_index(policy, root, config, db, projects, state, state_dir):
    observed = all_documents(root, policy["projects"])
    if state.get("index_files") == observed and index_health(db, projects, root):
        return False
    qmd = policy["qmd"]
    env = clean_environment()
    env.update(QMD_CONFIG_DIR=str(config.parent), INDEX_PATH=str(db),
               XDG_CACHE_HOME=str(db.parent.parent), NO_COLOR="1")
    args = [qmd["executable"], "--index", "index"]
    version = run_command([*args, "--version"], state_dir, env, 30, "QMD version check").stdout.decode().split()
    require(version[:2] == ["qmd", qmd["version"]], "QMD version differs from policy")
    run_command([*args, "update"], state_dir, env, 300, "Business QMD update")
    run_command([*args, "embed"], state_dir, env, 2100, "Business QMD embed")
    require(all_documents(root, policy["projects"]) == observed, "Knowledge documents changed during indexing; retry")
    require(index_health(db, projects, root), "QMD index or vector coverage verification failed")
    state["index_files"] = observed
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("list", "status", "begin", "complete", "abort", "refresh-index"))
    parser.add_argument("--project")
    parser.add_argument("--run-id")
    parser.add_argument("--decision", choices=("updated", "no_change"))
    parser.add_argument("--summary")
    parser.add_argument("--reason")
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--policy", type=Path, default=TEAM_ROOT / "policies" / "qmd.json")
    parser.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    parser.add_argument("--state", type=Path, default=TEAM_ROOT / ".harness" / "knowledge-sync")
    args = parser.parse_args()
    try:
        policy = read_policy(args.policy, args.registry)
        registered = read_registry(args.registry)
        require(policy["version"] == 2, "Only registry-backed policy v2 is supported")
        root, config, db = settings(policy)
        projects = {p["id"]: p for p in policy["projects"]}
        collections = {p: registered[p]["qmd_collection"] for p in projects}
        collections["_shared"] = policy["knowledge"]["shared_collection"]
        require(len(set(collections.values())) == len(collections), "Duplicate collection")
        sd = args.state.expanduser().absolute()
        require(sd.resolve() == sd, "State directory must be canonical")
        if args.mode == "list":
            report = {"status": "ok", "projects": {p: {"collection": collections[p],
                      "folder": str(project_folder(root, p))} for p in projects}}
        elif args.mode == "status" and not sd.exists():
            report = {"status": "ok", "pending": None, "projects": {},
                      "index_healthy": index_health(db, collections, root)}
        else:
            if not sd.exists():
                sd.mkdir(mode=0o700, parents=True, exist_ok=True)
            require(safe_directory(sd), "Unsafe state directory")
            lock = os.open(sd, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print(json.dumps({"status": "busy", "reason": "another operation is executing"}))
                    return 0
                statefile = sd / "state.json"
                state = load_state(statefile)
                pending = state.get("pending")
                if args.mode == "status":
                    report = {"status": "ok", "pending": pending, "projects": state["projects"],
                              "last_abort": state.get("last_abort"), "index_healthy": index_health(db, collections, root)}
                elif args.mode == "begin":
                    require(args.project in projects, "Unknown or missing --project")
                    if pending:
                        report = {"status": "busy", "project": pending["project"], "run_id": pending["run_id"]}
                    else:
                        prior = state["projects"].get(args.project)
                        target = snapshot(projects[args.project], prior, root)
                        if prior and all(target[k] == prior[k] for k in ("sources", "documents")) and not args.audit:
                            report = {"status": "unchanged", "project": args.project}
                        else:
                            changes = summarize_changes(target, prior)
                            pending = {"run_id": uuid.uuid4().hex, "project": args.project, "started_at": now(),
                                       "audit": args.audit, "first_review": prior is None, "snapshot": target,
                                       "changes": changes, "folder": str(project_folder(root, args.project))}
                            state["pending"] = pending
                            atomic_write(sd, statefile, json_bytes(state))
                            report = {"status": "review_required", **pending}
                elif args.mode == "refresh-index":
                    if pending:
                        report = {"status": "busy", "project": pending["project"], "run_id": pending["run_id"]}
                    else:
                        refreshed = refresh_index(policy, root, config, db, collections, state, sd)
                        atomic_write(sd, statefile, json_bytes(state))
                        report = {"status": "refreshed" if refreshed else "unchanged"}
                else:
                    require(pending and args.run_id == pending["run_id"], "No matching pending run ID")
                    project_id = pending["project"]
                    if args.mode == "abort":
                        require(args.reason and args.reason.strip(), "--reason is required")
                        state["last_abort"] = {"run_id": args.run_id, "project": project_id,
                                               "reason": args.reason, "at": now()}
                        state["pending"] = None
                        atomic_write(sd, statefile, json_bytes(state))
                        report = {"status": "aborted", "project": project_id, "checkpoint_advanced": False,
                                  "warning": "Knowledge edits are not reverted; next run must review them"}
                    else:
                        require(args.decision and args.summary and args.summary.strip(), "--decision and --summary required")
                        prior = state["projects"].get(project_id)
                        target = snapshot(projects[project_id], prior, root)
                        require(target["sources"] == pending["snapshot"]["sources"], "Stable Git snapshot changed; abort and replan")
                        old_files = pending["snapshot"]["documents"]
                        require(old_files.keys() <= target["documents"].keys(), "Document deletion blocked; restore or request owner review")
                        changed = old_files != target["documents"]
                        require((args.decision == "updated") == changed, "Decision does not match knowledge file changes")
                        refreshed = refresh_index(policy, root, config, db, collections, state, sd)
                        require(snapshot(projects[project_id], prior, root) == target, "Source or knowledge drift during indexing; retry")
                        state["projects"][project_id] = {**target, "run_id": args.run_id, "decision": args.decision,
                                                        "summary": args.summary, "completed_at": now()}
                        state["pending"] = None
                        atomic_write(sd, statefile, json_bytes(state))
                        report = {"status": "completed", "project": project_id, "run_id": args.run_id,
                                  "decision": args.decision, "index_refreshed": refreshed, "checkpoint_advanced": True}
            finally:
                os.close(lock)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    except (MaintenanceError, InvalidData, OSError, KeyError, ValueError, TypeError, sqlite3.Error) as error:
        print(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
