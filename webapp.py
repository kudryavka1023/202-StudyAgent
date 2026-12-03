"""StudyAgent 轻量 Web 入口（Flask）。

接口（架构设计 §3）：
- GET  /                 聊天页
- POST /api/chat          {"message": "..."} -> TurnResult
- POST /api/confirm       {"plan_id": "...", "approve": true|false} -> TurnResult
- POST /api/reset         清空会话（不删数据库）
- GET  /api/trace?limit=  最近轨迹
- GET  /api/health        基准日/预算/模型配置/计数

单用户本地基线：会话在进程内存，单锁串行化 Agent 调用。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request

from agent import Agent
from config import Settings, format_banner, load_settings
from model import ModelAdapter, build_model
from store import Store
from trace import TraceLogger

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"


def _json_error(code: str, message: str, status: int = 400):
    return jsonify({"ok": False, "error": {"code": code, "message": message}}), status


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
        if not isinstance(plan_id, str) or not plan_id:
            return _json_error("bad_request", "plan_id 不能为空。")
        if not isinstance(approve, bool):
            return _json_error("bad_request", "approve 必须是布尔值。")
        try:
            with lock:
                result = agent.confirm_plan(plan_id, approve)
        except Exception as exc:
            app.logger.exception("confirm failed")
            return _json_error("internal_error", f"服务内部错误：{type(exc).__name__}", 500)
        return jsonify(
            {
                "ok": result.status not in ("no_pending", "plan_mismatch"),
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
