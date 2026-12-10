"""StudyAgent 轻量 Web 入口（Flask）。

接口（架构设计 §3）：
- GET  /                 聊天页
- POST /api/chat          {"message": "..."} -> TurnResult
- POST /api/tasks/draft   手动表单 -> 待确认计划（不写库）
- POST /api/confirm       {"plan_id": "...", "approve": true|false, "tasks"?: [...]} -> TurnResult
- POST /api/reset         清空会话（不删数据库）
- GET  /api/trace?limit=  最近轨迹
- GET  /api/health        基准日/预算/模型配置/计数
- GET  /api/config        读取 config.json 的非敏感运行配置
- POST /api/config        校验并保存 config.json（重启生效；不接触 .env）

单用户本地基线：会话在进程内存，单锁串行化 Agent 调用。
"""

from __future__ import annotations

import json
import math
import os
import threading
from datetime import date
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request

from agent import Agent
from config import BUDGET_KEYS, Settings, format_banner, load_settings
from model import ModelAdapter, build_model
from store import Store
from trace import TraceLogger

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
CONFIG_EDIT_KEYS = ("test_base_date", *BUDGET_KEYS)
MAX_INT_CONFIG = 1000
MAX_TIMEOUT_SECONDS = 600


def _json_error(code: str, message: str, status: int = 400):
    return jsonify({"ok": False, "error": {"code": code, "message": message}}), status


def _read_config_for_edit(path: Path) -> tuple[dict[str, Any], bool, str | None]:
    """读取原始 config.json；缺失/损坏时允许配置页重新写入。"""
    if not path.exists():
        return {}, False, None
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        return {}, True, f"config.json 读取失败：{exc}；保存时会重建该文件。"
    if not isinstance(data, dict):
        return {}, True, "config.json 顶层不是 JSON 对象；保存时会重建该文件。"
    return data, True, None


def _validate_config_update(payload: dict[str, Any]) -> dict[str, Any]:
    """校验网页提交的配置；只允许 config.json 中的运行配置键。"""
    if not payload:
        raise ValueError("没有可保存的配置项。")
    unknown = sorted(set(payload) - set(CONFIG_EDIT_KEYS))
    if unknown:
        raise ValueError(f"不支持的配置项：{', '.join(unknown)}。")

    updates: dict[str, Any] = {}
    if "test_base_date" in payload:
        raw = payload["test_base_date"]
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raise ValueError("test_base_date 必须是 YYYY-MM-DD 字符串，或留空。")
        raw = raw.strip()
        if raw:
            try:
                date.fromisoformat(raw)
            except ValueError as exc:
                raise ValueError("test_base_date 不是合法的 YYYY-MM-DD 日期。") from exc
        updates["test_base_date"] = raw

    for key in BUDGET_KEYS:
        if key not in payload:
            continue
        raw = payload[key]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f"{key} 必须是数字。")
        if key == "model_timeout_seconds":
            value = float(raw)
            if not math.isfinite(value) or value <= 0 or value > MAX_TIMEOUT_SECONDS:
                raise ValueError(
                    f"model_timeout_seconds 必须是 0 到 {MAX_TIMEOUT_SECONDS} 之间的正数。"
                )
            updates[key] = int(value) if value.is_integer() else value
        else:
            if not isinstance(raw, int) or raw <= 0 or raw > MAX_INT_CONFIG:
                raise ValueError(f"{key} 必须是 1 到 {MAX_INT_CONFIG} 之间的正整数。")
            updates[key] = raw

    return updates


def _write_config_file(path: Path, data: dict[str, Any]) -> None:
    """原子写入 config.json，避免中途失败留下半截文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def create_app(
    settings: Settings | None = None,
    store: Store | None = None,
    model: ModelAdapter | None = None,
    trace: TraceLogger | None = None,
) -> Flask:
    settings = settings or load_settings()
    store = store or Store(settings.db_path)
    trace = trace or TraceLogger(settings.trace_path)
    model = model or build_model(settings)
    agent = Agent(settings, store, model, trace)
    lock = threading.Lock()

    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
    app.json.ensure_ascii = False
    app.config["JSON_AS_ASCII"] = False
    app.extensions["studyagent"] = {
        "settings": settings,
        "store": store,
        "trace": trace,
        "agent": agent,
        "lock": lock,
    }

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'"
        )
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/health")
    def health():
        return jsonify(
            {
                "ok": True,
                "status": "ok",
                "base_date": settings.base_date.isoformat(),
                "weekday": settings.weekday_cn,
                "base_date_source": settings.base_date_source,
                "base_date_warning": settings.base_date_warning,
                "budget": settings.budget_public(),
                "model": settings.model_name,
                "model_configured": settings.model_configured,
                "db_path": str(store.db_path),
                "counts": store.counts(),
                "session": agent.state(),
                "warnings": settings.warnings(),
                "faults": dict(settings.faults),
            }
        )

    @app.get("/api/config")
    def get_config():
        raw, exists, read_error = _read_config_for_edit(settings.config_path)
        raw_base = raw.get("test_base_date")
        values: dict[str, Any] = {
            "test_base_date": raw_base.strip() if isinstance(raw_base, str) else "",
        }
        for key in BUDGET_KEYS:
            values[key] = getattr(settings, key)
        warnings = list(settings.warnings())
        if read_error and read_error not in warnings:
            warnings.insert(0, read_error)
        return jsonify(
            {
                "ok": True,
                "path": str(settings.config_path),
                "exists": exists,
                "values": values,
                "effective": {
                    "base_date": settings.base_date.isoformat(),
                    "base_date_source": settings.base_date_source,
                    **{key: getattr(settings, key) for key in BUDGET_KEYS},
                },
                "sources": {
                    "base_date": settings.base_date_source,
                    "budget": dict(settings.budget_source),
                },
                "warnings": warnings,
                "restart_required": False,
            }
        )

    @app.post("/api/config")
    def save_config():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _json_error("bad_request", "请求体必须是 JSON 对象。")
        try:
            updates = _validate_config_update(data)
        except ValueError as exc:
            return _json_error("invalid_config", str(exc))

        with lock:
            raw, exists, read_error = _read_config_for_edit(settings.config_path)
            for key, value in updates.items():
                if key == "test_base_date" and value == "":
                    raw.pop(key, None)
                else:
                    raw[key] = value
            try:
                _write_config_file(settings.config_path, raw)
            except OSError as exc:
                app.logger.exception("config write failed")
                return _json_error("config_write_failed", f"配置写入失败：{exc}", 500)

        return jsonify(
            {
                "ok": True,
                "path": str(settings.config_path),
                "exists": True,
                "values": updates,
                "warnings": [read_error] if read_error else [],
                "restart_required": True,
                "message": "配置已保存。重启 webapp.py 后生效；当前会话不会被清空。",
            }
        )

    @app.post("/api/tasks/draft")
    def draft_task():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _json_error("bad_request", "请求体必须是 JSON 对象。")
        try:
            with lock:
                result = agent.create_pending_task(data, source="manual_form")
        except Exception as exc:
            app.logger.exception("draft task failed")
            return _json_error("internal_error", f"服务内部错误：{type(exc).__name__}", 500)
        if result.status == "bad_request":
            return _json_error("invalid_task", result.reply)
        return jsonify({"ok": True, "result": result.to_dict()})

    @app.post("/api/chat")
    def chat():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _json_error("bad_request", "请求体必须是 JSON 对象。")
        message = data.get("message")
        if not isinstance(message, str) or not message.strip():
            return _json_error("bad_request", "message 不能为空。")
        if len(message) > 8000:
            return _json_error("bad_request", "message 过长（上限 8000 字符）。")
        try:
            with lock:
                result = agent.run_turn(message)
        except Exception as exc:  # 兜底：API 不应返回 HTML 堆栈
            app.logger.exception("chat failed")
            return _json_error("internal_error", f"服务内部错误：{type(exc).__name__}", 500)
        return jsonify({"ok": True, "result": result.to_dict()})

    @app.post("/api/confirm")
    def confirm():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _json_error("bad_request", "请求体必须是 JSON 对象。")
        plan_id = data.get("plan_id")
        approve = data.get("approve")
        tasks = data.get("tasks")
        if not isinstance(plan_id, str) or not plan_id:
            return _json_error("bad_request", "plan_id 不能为空。")
        if not isinstance(approve, bool):
            return _json_error("bad_request", "approve 必须是布尔值。")
        if tasks is not None and (
            not isinstance(tasks, list) or not all(isinstance(item, dict) for item in tasks)
        ):
            return _json_error("bad_request", "tasks 必须是任务对象数组。")
        try:
            with lock:
                result = agent.confirm_plan(plan_id, approve, tasks=tasks)
        except Exception as exc:
            app.logger.exception("confirm failed")
            return _json_error("internal_error", f"服务内部错误：{type(exc).__name__}", 500)
        return jsonify(
            {
                "ok": result.status not in ("no_pending", "plan_mismatch", "bad_request", "draft_incomplete"),
                "result": result.to_dict(),
            }
        )

    @app.post("/api/reset")
    def reset():
        try:
            with lock:
                payload = agent.reset()
        except Exception as exc:
            app.logger.exception("reset failed")
            return _json_error("internal_error", f"服务内部错误：{type(exc).__name__}", 500)
        return jsonify(payload)

    @app.get("/api/trace")
    def trace_events():
        raw = request.args.get("limit", "50")
        try:
            limit = int(raw)
        except ValueError:
            limit = 50
        limit = max(1, min(limit, 200))
        return jsonify({"ok": True, "events": trace.read_recent(limit)})

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return _json_error("not_found", "接口不存在。", 404)
        return error

    @app.errorhandler(405)
    def method_not_allowed(error):
        if request.path.startswith("/api/"):
            return _json_error("method_not_allowed", "请求方法不允许。", 405)
        return error

    return app


def main() -> int:
    settings = load_settings()
    print(format_banner(settings))
    for warning in settings.warnings():
        print(f"[警告] {warning}")
    if not settings.db_path.exists():
        print("[提示] 数据库不存在，将创建空库；请运行 python scripts/init_db.py 写入附录 C 样本。")
    if not settings.model_configured:
        print("[提示] 未配置 DEEPSEEK_API_KEY；聊天会返回明确错误，离线测试不受影响。")

    app = create_app(settings)
    port = int(os.getenv("PORT", "5000"))
    print(f"打开 http://127.0.0.1:{port} 开始使用（Ctrl+C 停止）")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
