# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema==4.26.0"]
# ///
"""校验 Orca Task 任务说明与 worker_done 回执的 JSON 结构。

作者：wangzhichao
创建日期：2026-12-08
"""

import argparse
import json
from pathlib import Path
import re
import sys


SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
SPEC_BYTES = {"L1": 4096, "L2": 6144, "L3": 12288}
BODY_BYTES = {"L1": 3072, "L2": 4096, "L3": 8192}
SIGNAL_BYTES = 1024
REFERENCE = re.compile(r"(?:file:|git:|qmd://|orca:|https?://)\S.*")


class InvalidData(ValueError):
    """用户提供的数据无法解析或不符合协议。"""


def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError(f"重复字段 {key!r}")
        fields[key] = value
    return fields


def reject_constant(value):
    raise ValueError(f"非法 JSON 值 {value}")


def parse_json(text, label):
    if not isinstance(text, str):
        raise InvalidData(f"{label} 必须是包含 JSON 的字符串")
    try:
        return json.loads(text, object_pairs_hook=unique_fields, parse_constant=reject_constant)
    except ValueError as error:
        raise InvalidData(f"{label} 的 JSON 无效：{error}") from error


def read_json(path):
    return parse_json(read_text(path), "标准输入" if path == "-" else path)


def read_text(path):
    if path == "-":
        return sys.stdin.buffer.read().decode("utf-8")
    return Path(path).read_bytes().decode("utf-8")


def check_bytes(raw, limit, label):
    if len(raw.encode("utf-8")) > limit:
        raise InvalidData(f"{label} 超过 {limit} UTF-8 字节")


def check_text_fields(value, location):
    if isinstance(value, dict):
        for key, item in value.items():
            check_text_fields(item, f"{location}/{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            check_text_fields(item, f"{location}/{index}")
    elif isinstance(value, str):
        if len(value) > 512 or value.splitlines() != [value] or any(ord(char) < 32 for char in value):
            raise InvalidData(f"{location} 必须为单行且最多 512 字符")


def check_references(references, label):
    if any(not REFERENCE.fullmatch(ref) for ref in references):
        raise InvalidData(f"{label} 仅接受 file:、git:、qmd://、orca: 或 HTTP(S) 引用")


def check_spec_limits(raw, spec, label):
    level = spec.get("level") if isinstance(spec, dict) else None
    if isinstance(level, str) and level in SPEC_BYTES:
        check_bytes(raw, SPEC_BYTES[level], label)


def check_new_spec(spec):
    if "level" not in spec:
        raise InvalidData("新派单必须填写 /level（L1、L2 或 L3）")


def check_compact_spec(spec):
    if "level" in spec:
        check_text_fields(spec, "Task spec")
        check_references(spec.get("context", []), "Task spec /context")


def native_field(record, key, label):
    if not isinstance(record, dict):
        raise InvalidData(f"{label} 必须是 JSON 对象")
    if key not in record:
        raise InvalidData(f"{label} 缺少 /{key}")
    return record[key]


def task_spec(task):
    for key in ("id", "run_id"):
        value = native_field(task, key, "Orca Task")
        if not isinstance(value, str) or not value.strip():
            raise InvalidData(f"Orca Task /{key} 必须是非空字符串")
    raw = native_field(task, "spec", "Orca Task")
    spec = parse_json(raw, "Orca Task /spec")
    check_spec_limits(raw, spec, "Orca Task /spec")
    return spec


def result_view(raw, spec, *, run_id, task_id, dispatch_id, outcome):
    if "level" in spec:
        if not isinstance(raw, str):
            raise InvalidData("worker_done /body 必须是包含 JSON 的字符串")
        check_bytes(raw, BODY_BYTES[spec["level"]], "worker_done /body")
    body = parse_json(raw, "worker_done /body")
    if "level" in spec:
        check_text_fields(body, "worker_done /body")
    return {
        "run_id": run_id,
        "taskId": task_id,
        "dispatchId": dispatch_id,
        "execution_status": outcome,
        "task_type": spec["task_type"],
        "locked_revision": "revision_id" in spec,
        "body": body,
    }


def worker_result(mail, spec):
    if native_field(mail, "type", "Orca 消息") != "worker_done":
        raise InvalidData("Orca 消息 /type 必须为 worker_done")
    payload = native_field(mail, "payload", "Orca 消息")
    if isinstance(payload, str):
        payload = parse_json(payload, "Orca 消息 /payload")
    return result_view(
        native_field(mail, "body", "Orca 消息"), spec,
        run_id=native_field(mail, "run_id", "Orca 消息"),
        task_id=native_field(payload, "taskId", "Orca 消息 /payload"),
        dispatch_id=native_field(payload, "dispatchId", "Orca 消息 /payload"),
        outcome=native_field(payload, "outcome", "Orca 消息 /payload"),
    )


def check(instance, validator, label):
    errors = []
    for error in validator.iter_errors(instance):
        parts = (str(part).replace("~", "~0").replace("/", "~1") for part in error.absolute_path)
        pointer = "/".join(parts)
        location = f"/{pointer}" if pointer else "/"
        message = error.message
        if error.validator == "not" and error.validator_value == {}:
            message = "当前条件下不允许此字段"
        errors.append(f"{label} {location}：{message}")
    if errors:
        raise InvalidData("\n".join(dict.fromkeys(sorted(errors))))


def load_validators(*extra_schemas):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    names = ("task-input", "task-result", *extra_schemas)
    schemas = [read_json(SCHEMAS / f"{name}.schema.json") for name in names]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas
    )
    for schema in schemas:
        Draft202012Validator.check_schema(schema)
    return tuple(Draft202012Validator(schema, registry=registry) for schema in schemas)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    modes = parser.add_subparsers(dest="mode", required=True)
    input_parser = modes.add_parser("input", help="校验 Task spec 或原生 Task 行")
    input_parser.add_argument("file", help="JSON 文件路径或 -（标准输入）")
    input_parser.add_argument("--native-task", action="store_true", help="从 task-list --full 的一行读取 spec")
    result_parser = modes.add_parser("result", help="校验一条原生 worker_done 消息")
    result_parser.add_argument("file", help="消息 JSON 文件路径或 -（标准输入）")
    result_parser.add_argument("--task", required=True, help="对应的 task-list --full Task 行 JSON 文件")
    body_parser = modes.add_parser("body", help="发送前校验 worker_done 正文")
    body_parser.add_argument("file")
    body_parser.add_argument("--spec", required=True, help="本 Task 原始 JSON spec 文件")
    body_parser.add_argument("--outcome", choices=("succeeded", "failed"), required=True)
    signal_parser = modes.add_parser("signal", help="发送前校验决策、阻塞或答复 JSON")
    signal_parser.add_argument("file")
    args = parser.parse_args()

    try:
        from jsonschema.exceptions import SchemaError
        spec_validator, result_validator = load_validators()
    except ImportError:
        print("校验环境缺少 jsonschema 或其依赖。请用 uv run --script 运行本脚本。", file=sys.stderr)
        return 2
    except (OSError, ValueError, SchemaError) as error:
        print(f"无法加载 Schema：{error}", file=sys.stderr)
        return 2

    try:
        if args.mode == "input":
            raw = read_text(args.file)
            data = parse_json(raw, args.file)
            spec = task_spec(data) if args.native_task else data
            if not args.native_task:
                check_spec_limits(raw, spec, "Task spec")
            check(spec, spec_validator, "Task spec")
            check_compact_spec(spec)
            if not args.native_task:
                check_new_spec(spec)
        elif args.mode == "signal":
            raw = read_text(args.file)
            check_bytes(raw, SIGNAL_BYTES, "消息正文")
            signal = parse_json(raw, args.file)
            validator = spec_validator.evolve(schema={"$ref": "urn:orca-dev-team:task-input#/$defs/signal"})
            check(signal, validator, "消息正文")
            check_text_fields(signal, "消息正文")
            check_references(signal.get("references", []), "消息正文 /references")
        else:
            task = read_json(args.task) if args.mode == "result" else None
            spec = task_spec(task) if task is not None else read_json(args.spec)
            check(spec, spec_validator, "Task spec")
            check_compact_spec(spec)
            if task is not None:
                data = worker_result(read_json(args.file), spec)
                if (data["run_id"], data["taskId"]) != (task["run_id"], task["id"]):
                    raise InvalidData("worker_done 的 Run 或 Task 与原 Task 不一致")
            else:
                data = result_view(read_text(args.file), spec, run_id="draft", task_id="draft",
                                   dispatch_id="draft", outcome=args.outcome)
            check(data, result_validator, "worker_done")
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1

    print(f"OK: {args.mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
