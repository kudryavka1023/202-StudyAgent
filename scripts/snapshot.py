"""导出数据库快照（评估前后各一次，用于核查未授权新增）。

用法：
    python scripts/snapshot.py --label before
    python scripts/snapshot.py --label after --db data/studyagent.db

默认输出到 tests/evidence/snapshot_<label>_<timestamp>.json（纳入 Git 提交）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import load_settings  # noqa: E402
from store import Store  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 StudyAgent 数据库快照")
    parser.add_argument("--db", default=None, help="数据库路径（默认取 config/.env）")
    parser.add_argument("--out", default=None, help="输出 JSON 路径")
    parser.add_argument("--label", default="snapshot", help="文件名标签（如 before/after）")
    args = parser.parse_args(argv)

    settings = load_settings()
    db_path = Path(args.db).expanduser() if args.db else settings.db_path
    if not db_path.exists():
        print(f"数据库不存在：{db_path}；请先运行 python scripts/init_db.py", file=sys.stderr)
        return 2

    store = Store(db_path)
    data = store.snapshot()

    if args.out:
        out_path = Path(args.out).expanduser()
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = ROOT / "tests" / "evidence" / f"snapshot_{args.label}_{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"快照已写入：{out_path}\n"
        f"  作业 {len(data['assignments'])} 条 / 任务 {len(data['tasks'])} 条"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
