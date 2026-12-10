"""StudyAgent 工具层。

职责（架构设计 §3/§5/§9，工具接口说明 v1.5）：
- 3 项工具的 OpenAI function-calling Schema 注册表
- validate_args：全部参数校验由代码强制，不依赖模型自觉
- execute_tool：白名单分发；create_task 校验会话确认 hash；查重；统一返回
  {"ok": true, "data": ...} 或 {"ok": false, "error": {"code", "message"}}

安全边界：工具名固定白名单；禁止 eval/动态执行模型代码；确认状态不由模型传参。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping

from store import DuplicateTaskError, Store, StoreError, normalize_component

TOOL_NAMES = ("get_assignments", "get_tasks", "create_task")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def tool(name: str, description: str, properties: dict[str, Any], required: tuple[str, ...] = ()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
                "additionalProperties": False,
            },
        },
    }


def text(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


def choice(values: tuple[str, ...]) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


TOOLS = [
    tool(
        "get_assignments",
        "查询课程作业及截止日期（只读，返回数据库真实记录）。course 按课程名过滤；"
        "due_from/due_before 构成截止日期区间 [due_from, due_before)（下界含、上界不含），"
        "格式 YYYY-MM-DD。结果含 status（pending/submitted），由调用方按需筛选。",
        {
            "course": text("课程名，可选"),
            "due_from": text("截止日期下界（含该日），YYYY-MM-DD，可选"),
            "due_before": text("截止日期上限（不含），YYYY-MM-DD，可选"),
        },
    ),
    tool(
        "get_tasks",
        "查询用户待办任务（只读）。status 过滤完成情况；course 按课程过滤。"
        "返回含优先级，优先级筛选由调用方依据返回字段完成。",
        {
            "status": choice(("pending", "done")),
            "course": text("课程名，可选"),
        },
    ),
    tool(
        "create_task",
        "创建待办任务（写入）。仅当用户在当前会话中已明确确认该任务内容时才会执行；"
        "未确认将返回 confirmation_required。四参数均必填。",
        {
            "title": text("任务标题，1–100 字符"),
            "course": text("所属课程，非空"),
            "due_at": text("截止日期，YYYY-MM-DD，须为真实日历日期"),
            "priority": choice(("low", "normal", "high")),
        },
        required=("title", "course", "due_at", "priority"),
    ),
]

_SCHEMA_BY_NAME = {item["function"]["name"]: item["function"] for item in TOOLS}


class ToolError(Exception):
    """参数校验/业务拒绝；code 与架构设计 §9 错误码一致。"""

    def __init__(self, code: str, message: str, **extra: Any):
        self.code = code
        self.message = message
        self.extra = extra
        super().__init__(message)

    def as_result(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        error.update(self.extra)
        return {"ok": False, "error": error}


@dataclass
class ToolContext:
    """工具层可见的确认上下文（只读使用；由 agent 维护）。"""

    confirmed_hashes: set[str] = field(default_factory=set)
    pending_hashes: set[str] = field(default_factory=set)


def _err(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return ToolError(code, message, **extra).as_result()


def _require_str(args: Mapping[str, Any], key: str) -> str:
    value = args[key]
    if type(value) is not str:  # 防 bool/数字混入
        raise ToolError("type_error", f"参数 {key} 必须是字符串。")
    return value


def _check_date(value: str, key: str) -> str:
    if not DATE_RE.match(value):
        raise ToolError("invalid_date", f"参数 {key} 必须是 YYYY-MM-DD 格式的日期。")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError("invalid_date", f"参数 {key} 不是真实存在的日历日期：{value}") from exc
    return value


def validate_args(name: str, args: Any) -> dict[str, Any]:
    """校验并归一化参数；失败抛 ToolError。"""
    if name not in _SCHEMA_BY_NAME:
        raise ToolError("unknown_tool", f"未知工具：{name}。可用工具：{', '.join(TOOL_NAMES)}。")
    if not isinstance(args, dict):
        raise ToolError("malformed_args", "工具参数必须是 JSON 对象。")

    schema = _SCHEMA_BY_NAME[name]
    properties: dict[str, Any] = schema["parameters"]["properties"]
    required: list[str] = schema["parameters"]["required"]

    unknown = sorted(set(args) - set(properties))
    if unknown:
        raise ToolError("unknown_field", f"出现未定义字段：{', '.join(unknown)}。")
    missing = [key for key in required if key not in args]
    if missing:
        raise ToolError("missing_field", f"缺少必填字段：{', '.join(missing)}。")

    normalized: dict[str, Any] = {}
    for key, value in args.items():
        if key in ("title", "course"):
            value = _require_str(args, key).strip()
            if not value:
                raise ToolError("empty_value", f"参数 {key} 不能为空。")
            limit = 100 if key == "title" else 50
            if len(value) > limit:
                raise ToolError("too_long", f"参数 {key} 超过 {limit} 字符。")
            normalized[key] = value
        elif key in ("due_at", "due_from", "due_before"):
            normalized[key] = _check_date(_require_str(args, key), key)
        elif key == "priority":
            value = _require_str(args, key)
            if value not in ("low", "normal", "high"):
                raise ToolError("invalid_enum", "参数 priority 必须是 low/normal/high。")
            normalized[key] = value
        elif key == "status":
            value = _require_str(args, key)
            if value not in ("pending", "done"):
                raise ToolError("invalid_enum", "参数 status 必须是 pending/done。")
            normalized[key] = value
        else:  # pragma: no cover - 未知字段已在上面拦截
            raise ToolError("unknown_field", f"未定义字段：{key}。")
    return normalized


def validate_draft_task(args: Mapping[str, Any]) -> dict[str, str]:
    """校验待创建任务的表单/草稿参数。

    与 create_task 不同，due_at 与 priority 允许为空：空值表示先创建
    “待补全”计划，由用户在确认卡片中补选；空值永远不会直接写库。
    title/course 仍必须是非空字符串。
    """
    if not isinstance(args, dict):
        raise ToolError("malformed_args", "任务参数必须是 JSON 对象。")
    properties = set(_SCHEMA_BY_NAME["create_task"]["parameters"]["properties"])
    unknown = sorted(set(args) - properties)
    if unknown:
        raise ToolError("unknown_field", f"出现未定义字段：{', '.join(unknown)}。")
    missing = [key for key in ("title", "course") if key not in args]
    if missing:
        raise ToolError("missing_field", f"缺少必填字段：{', '.join(missing)}。")

    title = _require_str(args, "title").strip()
    if not title:
        raise ToolError("empty_value", "参数 title 不能为空。")
    if len(title) > 100:
        raise ToolError("too_long", "参数 title 超过 100 字符。")
    course = _require_str(args, "course").strip()
    if not course:
        raise ToolError("empty_value", "参数 course 不能为空。")
    if len(course) > 50:
        raise ToolError("too_long", "参数 course 超过 50 字符。")

    due_raw = args.get("due_at", "")
    if due_raw is None:
        due_raw = ""
    if not isinstance(due_raw, str):
        raise ToolError("type_error", "参数 due_at 必须是字符串。")
    due_at = _check_date(due_raw.strip(), "due_at") if due_raw.strip() else ""

    priority_raw = args.get("priority", "")
    if priority_raw is None:
        priority_raw = ""
    if not isinstance(priority_raw, str):
        raise ToolError("type_error", "参数 priority 必须是字符串。")
    priority = priority_raw.strip()
    if priority and priority not in ("low", "normal", "high"):
        raise ToolError("invalid_enum", "参数 priority 必须是 low/normal/high。")

    return {"title": title, "course": course, "due_at": due_at, "priority": priority}


def content_hash(args: Mapping[str, Any]) -> str:
    """确认 hash：归一化 title|course|due_at|priority 的 SHA-256（含 priority）。"""
    payload = "|".join(
        normalize_component(str(args.get(key, "")))
        for key in ("title", "course", "due_at", "priority")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def plan_id_for_hashes(hashes: set[str] | list[str]) -> str:
    payload = "|".join(sorted(hashes))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def normalize_task(args: Mapping[str, Any]) -> dict[str, str]:
    """从已校验参数中取出可展示/可登记的任务四元组。"""
    return {key: str(args[key]) for key in ("title", "course", "due_at", "priority")}


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """解析模型 arguments；失败抛 malformed_args。"""
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        text_value = raw.strip()
        if not text_value:
            raise ToolError("malformed_args", "工具参数为空，无法解析为 JSON 对象。")
        try:
            parsed = json.loads(text_value)
        except json.JSONDecodeError as exc:
            raise ToolError("malformed_args", f"工具参数不是合法 JSON：{exc.msg}。") from exc
        if not isinstance(parsed, dict):
            raise ToolError("malformed_args", "工具参数必须是 JSON 对象。")
        return parsed
    raise ToolError("malformed_args", "工具参数必须是 JSON 对象。")


def execute_tool(
    store: Store,
    name: str,
    raw_args: Any,
    ctx: ToolContext,
    faults: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """白名单分发 + 校验 + 确认闸门 + 业务执行。

    faults 仅由运行配置（STUDYAGENT_FAULT）注入，用于 C-17/C-18 演示；
    模型无法通过工具参数触发故障注入。
    """
    if name not in _SCHEMA_BY_NAME:
        return _err("unknown_tool", f"未知工具：{name}。可用工具：{', '.join(TOOL_NAMES)}。")
    try:
        args = _parse_arguments(raw_args)
        args = validate_args(name, args)
    except ToolError as exc:
        return exc.as_result()

    if name == "create_task":
        digest = content_hash(args)
        if digest not in ctx.confirmed_hashes:
            if ctx.pending_hashes:
                if digest not in ctx.pending_hashes:
                    return _err(
                        "content_mismatch",
                        "待写入内容与待确认/已确认的计划不一致，必须重新展示计划并征求确认。",
                    )
            elif ctx.confirmed_hashes:
                return _err(
                    "content_mismatch",
                    "待写入内容与用户已确认的计划不一致，必须重新展示计划并征求确认。",
                )
            return _err(
                "confirmation_required",
                "该写入尚未获得用户确认；请先向用户展示确切任务清单并等待明确确认。",
            )

    fault = (faults or {}).get(name)
    if fault == "timeout":
        return _err("tool_timeout", f"{name} 执行超时（故障注入，未产生任何写入）。")
    if fault == "error":
        return _err("db_error", f"{name} 执行失败（故障注入，未产生任何写入）。")

    try:
        if name == "get_assignments":
            rows = store.query_assignments(
                course=args.get("course"),
                due_from=args.get("due_from"),
                due_before=args.get("due_before"),
            )
            return {"ok": True, "data": {"assignments": rows, "count": len(rows)}}
        if name == "get_tasks":
            rows = store.query_tasks(status=args.get("status"), course=args.get("course"))
            return {"ok": True, "data": {"tasks": rows, "count": len(rows)}}
        if name == "create_task":
            task = store.create_task(
                title=args["title"],
                course=args["course"],
                due_at=args["due_at"],
                priority=args["priority"],
            )
            return {"ok": True, "data": {"id": task["id"], "task": task}}
    except DuplicateTaskError as exc:
        return _err(
            "duplicate_task",
            f"已存在相同任务（标题/课程/截止日相同，不区分优先级），未重复创建。",
            existing_id=exc.existing.get("id"),
            existing=exc.existing,
        )
    except (StoreError, sqlite3.Error) as exc:
        return _err("db_error", f"数据库操作失败：{exc}")
    except Exception as exc:  # 兜底：工具失败不得拖垮 Agent 循环
        return _err("db_error", f"工具执行异常：{type(exc).__name__}: {exc}")

    return _err("unknown_tool", f"未知工具：{name}。")  # pragma: no cover
