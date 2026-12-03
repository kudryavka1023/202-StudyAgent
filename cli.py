"""StudyAgent 命令行入口（可选；与 Web 共用同一 Agent 核心）。

用法：
    python cli.py

命令：
    /help    查看帮助
    /state   查看会话状态与待确认计划
    /trace   查看最近工具调用
    /reset   重置会话（不删除数据库）
    /quit    退出
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import Agent  # noqa: E402
from config import format_banner, load_settings  # noqa: E402
from model import build_model  # noqa: E402
from store import Store  # noqa: E402
from trace import TraceLogger  # noqa: E402


def _print_result(result) -> None:
    print(f"\nStudyAgent[{result.status}]> {result.reply}")
    if result.pending:
        pending = result.pending
        print(f"\n待确认计划 {pending['plan_id']}（共 {pending['count']} 项，尚未写入数据库）：")
        for index, task in enumerate(pending["tasks"], start=1):
            print(
                f"  {index}. {task['title']} | {task['course']} | "
                f"{task['due_at']} | {task['priority']}"
            )
    if result.writes:
        print("已写入：")
        for task in result.writes:
            print(f"  - {task['title']}（ID {task['id']}）")
    if result.usage:
        print(
            f"  [模型 {result.usage['model_steps']} 次 / 工具 {result.usage['tool_calls']} 次]"
        )


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    settings = load_settings()
    print(format_banner(settings))
    for warning in settings.warnings():
        print(f"[警告] {warning}")
    if not settings.model_configured:
        print("[提示] 未配置 DEEPSEEK_API_KEY；聊天会返回明确错误，离线测试不受影响。")
    if not settings.db_path.exists():
        print("[提示] 数据库不存在，请先运行 python scripts/init_db.py")

    agent = Agent(
        settings,
        Store(settings.db_path),
        build_model(settings),
        TraceLogger(settings.trace_path),
    )
    print("\n输入 /help 查看命令，/quit 退出。")

    while True:
        try:
            line = input("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            return 0
        if not line:
            continue
        if line in ("/quit", "/exit", "quit", "exit"):
            print("再见。")
            return 0
        if line == "/help":
            print(
                "直接输入自然语言提问；/state 会话状态；/trace 最近轨迹；"
                "/reset 重置会话；/quit 退出。"
            )
            continue
        if line == "/state":
            print(json.dumps(agent.state(), ensure_ascii=False, indent=2))
            continue
        if line == "/reset":
            agent.reset()
            print("会话已重置；数据库中的作业与任务未删除。")
            continue
        if line == "/trace":
            events = agent.trace.read_recent(20)
            if not events:
                print("还没有工具调用。")
            for event in events:
                if event.get("event") == "tool_call":
                    state = "ok" if event.get("ok") else (event.get("error") or {}).get("code", "failed")
                    print(f"  {event.get('ts', '')} {event.get('tool')} -> {state}")
                else:
                    print(f"  {event.get('ts', '')} {event.get('event')} {event.get('status', '')}")
            continue

        try:
            result = agent.run_turn(line)
        except Exception as exc:  # CLI 兜底：不让异常直接终止进程
            print(f"\n[错误] {type(exc).__name__}: {exc}")
            continue
        _print_result(result)

        if result.pending:
            try:
                answer = input("\n确认创建以上任务？(y/n) > ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\n再见。")
                return 0
            if answer in ("y", "yes", "确认", "是", "好"):
                result = agent.confirm_plan(result.pending["plan_id"], True)
                _print_result(result)
            elif answer in ("n", "no", "取消", "否", "不"):
                result = agent.confirm_plan(result.pending["plan_id"], False)
                _print_result(result)


if __name__ == "__main__":
    raise SystemExit(main())
