"""测试共用工具：临时 SQLite、脚本化假模型、工具调用构造器。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402
from store import Store  # noqa: E402

SEED_ASSIGNMENTS = [
    {"course": "数据结构", "title": "链表实验报告", "due_at": "2026-11-09", "status": "pending"},
    {"course": "数据库原理", "title": "SQL综合练习", "due_at": "2026-11-11", "status": "pending"},
    {"course": "软件工程", "title": "用例建模作业", "due_at": "2026-11-13", "status": "pending"},
    {"course": "操作系统", "title": "进程调度实验", "due_at": "2026-11-20", "status": "submitted"},
]

SEED_TASKS = [
    {"title": "复习链表与栈", "course": "数据结构", "due_at": "2026-11-08", "priority": "high", "status": "pending"},
    {"title": "SQL 错题整理", "course": "数据库原理", "due_at": "2026-11-10", "priority": "normal", "status": "pending"},
    {"title": "预习进程调度章节", "course": "操作系统", "due_at": "2026-11-07", "priority": "low", "status": "done"},
]


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "base_date": date(2026, 11, 6),
        "base_date_source": "config",
        "base_date_warning": None,
        "max_model_steps": 6,
        "max_tool_calls": 16,
        "max_session_turns": 12,
        "model_timeout_seconds": 30,
        "api_key": "test-key",
        "model_name": "fake-model",
    }
    values.update(overrides)
    return Settings(**values)


def make_temp_store(case: unittest.TestCase, *, seed: bool = True) -> Store:
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    store = Store(Path(tmp.name) / "test.db")
    if seed:
        store.seed(SEED_ASSIGNMENTS, SEED_TASKS)
    return store


def tool_call(name: str, arguments: Any, call_id: str = "call_1") -> dict[str, Any]:
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False)
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def text_response(content: str) -> dict[str, Any]:
    return {"role": "assistant", "content": content, "tool_calls": []}


def tool_response(calls: list[dict[str, Any]], content: str | None = None) -> dict[str, Any]:
    return {"role": "assistant", "content": content, "tool_calls": calls}


class FakeModel:
    """按脚本依次返回响应；可用于无 API Key 的离线测试。"""

    def __init__(self, responses: list[Any]):
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        self.calls.append(messages)
        if not self.responses:
            raise AssertionError("FakeModel 脚本已耗尽，但 Agent 仍在请求模型")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(messages, tools)
        return item


Scripted = Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]]
