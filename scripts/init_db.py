"""初始化 StudyAgent SQLite 数据库（建表 + 附录 C.1 样本 + 任务样本）。

用法：
    python scripts/init_db.py              # 空库时写入样本；已有数据则跳过
    python scripts/init_db.py --reset      # 删除现有数据库后重建（破坏性，需明确指定）
    python scripts/init_db.py --db path.db # 指定数据库路径

样本来源：《实验三.md》附录 C.1；任务样本覆盖 状态×优先级，保证 C-05~07 可核查。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import format_banner, load_settings  # noqa: E402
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="初始化 StudyAgent 数据库")
    parser.add_argument("--db", default=None, help="数据库路径（默认取 config/.env 的 data/studyagent.db）")
    parser.add_argument("--reset", action="store_true", help="删除现有数据库并重建（破坏性）")
    parser.add_argument("--quiet", action="store_true", help="只输出结果")
    args = parser.parse_args(argv)

    settings = load_settings()
    db_path = Path(args.db).expanduser() if args.db else settings.db_path

    if not args.quiet:
        print(format_banner(settings))

    if args.reset and db_path.exists():
        db_path.unlink()
        print(f"已删除旧数据库：{db_path}")

    store = Store(db_path)
    counts = store.counts()
    if not store.is_empty():
        print(
            f"数据库已有数据（作业 {counts['assignments']} 条 / 任务 {counts['tasks']} 条），"
            "未覆盖。需要重建请使用 --reset。"
        )
        return 0

    seeded = store.seed(SEED_ASSIGNMENTS, SEED_TASKS)
    final = store.counts()
    print(
        f"初始化完成：{db_path}\n"
        f"  作业 {seeded['assignments']} 条（附录 C.1：3 未完成 + 1 已提交）\n"
        f"  任务 {seeded['tasks']} 条（2 待办 + 1 已完成，覆盖 high/normal/low）"
    )
    print(f"  当前计数：作业 {final['assignments']} / 任务 {final['tasks']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
