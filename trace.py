"""JSONL 执行轨迹（架构设计 §8）。

记录内容：
- 每次工具调用：ts/turn/step/tool/args/ok/data|error/duration_ms/base_date/source
- 确认事件：PENDING/CONFIRMED/CANCELLED/FALLBACK/PLAN_PARSE_FAILED 等
- 每轮摘要：模型请求数/工具数/状态/实际生效预算及来源

logs/ 为运行时目录（gitignore）；评估证据由 scripts 导出到 tests/evidence/。
"""

from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BEIJING = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(BEIJING).isoformat(timespec="milliseconds")


class TraceLogger:
    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()

    def _write(self, record: dict[str, Any]) -> None:
        if self.path is None:
            return
        record = {"ts": _now_iso(), **record}
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def log_call(
        self,
        *,
        turn_id: str,
        step: int,
        tool: str,
        args: Any,
        result: dict[str, Any],
        duration_ms: float,
        base_date: str,
        base_date_source: str,
        executed: bool = True,
    ) -> None:
        self._write(
            {
                "event": "tool_call",
                "turn_id": turn_id,
                "step": step,
                "tool": tool,
                "args": args,
                "ok": bool(result.get("ok")),
                "data": result.get("data"),
                "error": result.get("error"),
                "duration_ms": round(duration_ms, 2),
                "executed": executed,
                "base_date": base_date,
                "base_date_source": base_date_source,
            }
        )

    def log_confirmation(
        self,
        event: str,
        *,
        plan_id: str | None = None,
        source: str | None = None,
        count: int | None = None,
        detail: str | None = None,
    ) -> None:
        self._write(
            {
                "event": event,
                "plan_id": plan_id,
                "pending_source": source,
                "count": count,
                "detail": detail,
            }
        )

    def log_turn(
        self,
        *,
        turn_id: str,
        session_id: str,
        model_steps: int,
        tool_calls: int,
        status: str,
        budget: dict[str, Any],
        base_date: str,
        base_date_source: str,
    ) -> None:
        self._write(
            {
                "event": "turn_summary",
                "turn_id": turn_id,
                "session_id": session_id,
                "model_steps": model_steps,
                "tool_calls": tool_calls,
                "status": status,
                "budget": budget,
                "base_date": base_date,
                "base_date_source": base_date_source,
            }
        )

    def read_recent(self, limit: int = 100) -> list[dict[str, Any]]:
        if self.path is None or not self.path.exists():
            return []
        limit = max(1, min(int(limit), 500))
        items: deque[dict[str, Any]] = deque(maxlen=limit)
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        items.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return []
        return list(items)
