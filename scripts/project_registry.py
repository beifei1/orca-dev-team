#!/usr/bin/env python3
"""读取和校验项目注册表，为 Orca 派单提供仓库与知识库入口。

作者：wangzhichao
创建日期：2026-12-08
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys

from validate import InvalidData, read_json


REGISTRY_PATH = Path(__file__).resolve().parents[1] / "projects.json"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
REPO_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
DOCUMENT = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)*[A-Za-z0-9][A-Za-z0-9_.-]*\.md\Z")


def require(condition, message):
    if not condition:
        raise InvalidData(message)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def read_registry(path=REGISTRY_PATH):
    try:
        data = read_json(path)
    except UnicodeError as error:
        raise InvalidData("项目注册表须使用 UTF-8 编码") from error
    require(isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1,
            "项目注册表版本无效")
    projects = data.get("projects")
    require(isinstance(projects, dict) and projects, "项目注册表为空或无效")
    seen_ids, seen_paths = set(), set()
    for project_id, project in projects.items():
        require(matches(SLUG, project_id) and isinstance(project, dict), f"项目记录无效：{project_id}")
        title = project.get("title")
        require(isinstance(title, str) and title.strip() and title.splitlines() == [title]
                and not any(ord(char) < 32 for char in title), f"项目名称无效：{project_id}")
        require(matches(SLUG, project.get("qmd_collection")), f"QMD Collection 无效：{project_id}")
        if "orca_project_group_id" in project:
            require(matches(REPO_ID, project["orca_project_group_id"]), f"Orca 项目组 ID 无效：{project_id}")
        repos = project.get("repositories")
        require(isinstance(repos, dict) and repos, f"项目未登记 Git 仓库：{project_id}")
        for repo_id, repo in repos.items():
            require(matches(REPO_ID, repo_id) and repo_id not in seen_ids and isinstance(repo, dict),
                    f"Repo UUID 无效或重复：{project_id}/{repo_id}")
            name, location = repo.get("name"), repo.get("path")
            require(matches(SLUG, name), f"仓库名称无效：{repo_id}")
            require(isinstance(location, str) and location.strip() == location
                    and not any(ord(char) < 32 for char in location)
                    and (location.startswith("~/") or Path(location).is_absolute()),
                    f"仓库路径无效：{repo_id}")
            absolute = os.path.normpath(os.path.expanduser(location))
            require(absolute not in seen_paths, f"仓库路径重复：{repo_id}")
            seen_ids.add(repo_id)
            seen_paths.add(absolute)
    return projects


def project_context(collection, documents):
    require(all(matches(DOCUMENT, document) for document in documents), "QMD 文档必须是集合内的相对 Markdown 路径")
    return [f"qmd://{collection}/{document}" for document in dict.fromkeys(documents)]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("project", help="项目 ID")
    parser.add_argument("--document", action="append", default=[], help="选取该 QMD 集合内的相对文档路径")
    args = parser.parse_args()
    try:
        project = read_registry().get(args.project)
        require(project is not None, f"未登记项目：{args.project}")
        repos = {repo_id: {**repo, "path": str(Path(repo["path"]).expanduser())}
                 for repo_id, repo in project["repositories"].items()}
        result = {**project, "project": args.project, "repositories": repos,
                  "context": project_context(project["qmd_collection"], args.document)}
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
