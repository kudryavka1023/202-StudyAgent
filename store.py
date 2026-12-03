"""StudyAgent 存储层（SQLite）。

职责（架构设计 §3/§6）：
- 建表（assignments / tasks）与连接/事务管理
- 作业查询（课程、截止日期区间 [due_from, due_before)）
- 任务查询（状态、课程）
- 任务创建（应用层查重 + dedup_key UNIQUE 兜底）
- 评估快照

写路径约定：运行时任务写入只经过 create_task；作业表只读；无删除/修改路径。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

BEIJING = timezone(timedelta(hours=8))

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS assignments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  course TEXT NOT NULL,
  title  TEXT NOT NULL,
  due_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','submitted'))
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  course TEXT NOT NULL,
  due_at TEXT NOT NULL,
  priority TEXT NOT NULL CHECK (priority IN ('low','normal','high')),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done')),
  created_at TEXT NOT NULL,
  dedup_key TEXT NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_assignments_due ON assignments(due_at);
CREATE INDEX IF NOT EXISTS idx_assignments_course ON assignments(course);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_at);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""

ASSIGNMENT_COLUMNS = "id, course, title, due_at, status"
TASK_COLUMNS = "id, title, course, due_at, priority, status, created_at"


class StoreError(Exception):
    """存储层业务异常（由 tools 层映射为 db_error）。"""


class DuplicateTaskError(StoreError):
    """查重命中；携带既有任务记录（含真实 ID 与优先级）。"""

    def __init__(self, existing: Mapping[str, Any]):
        self.existing = dict(existing)
        super().__init__(f"任务已存在（id={self.existing.get('id')}）")


def normalize_component(value: str) -> str:
    """strip + casefold + 空白折叠。"""
    return " ".join(str(value).strip().casefold().split())


def make_dedup_key(title: str, course: str, due_at: str) -> str:
    """查重键：归一化 title|course|due_at（不含 priority，REV-04 口径）。"""
    return "|".join(
        (
            normalize_component(title),
            normalize_component(course),
            normalize_component(due_at),
        )
    )


def _now_iso() -> str:
    return datetime.now(BEIJING).replace(microsecond=0).isoformat()


class Store:
    """SQLite 存储门面；每次操作使用独立连接，成功提交、异常回滚。"""

    def __init__(self, db_path: str | Path, *, ensure_schema: bool = True):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if ensure_schema:
            self.ensure_schema()

    # ---------- 连接与建表 ----------

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ---------- 作业查询（只读） ----------

    def query_assignments(
        self,
        course: str | None = None,
        due_from: str | None = None,
        due_before: str | None = None,
    ) -> list[dict[str, Any]]:
        """按课程与截止日期区间 [due_from, due_before) 查询作业。"""
        sql = f"SELECT {ASSIGNMENT_COLUMNS} FROM assignments WHERE 1=1"
        params: list[Any] = []
        if course is not None and course != "":
            sql += " AND course = ?"
            params.append(course)
        if due_from is not None and due_from != "":
            sql += " AND due_at >= ?"
            params.append(due_from)
        if due_before is not None and due_before != "":
            sql += " AND due_at < ?"
            params.append(due_before)
        sql += " ORDER BY due_at ASC, id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ---------- 任务查询（只读） ----------

    def query_tasks(
        self,
        status: str | None = None,
        course: str | None = None,
    ) -> list[dict[str, Any]]:
        """查询任务；待办在前，再按截止日与 ID 排序。"""
        sql = f"SELECT {TASK_COLUMNS} FROM tasks WHERE 1=1"
        params: list[Any] = []
        if status is not None and status != "":
            sql += " AND status = ?"
            params.append(status)
        if course is not None and course != "":
            sql += " AND course = ?"
            params.append(course)
        sql += (
            " ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END,"
            " due_at ASC, id ASC"
        )
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ---------- 任务创建（唯一运行时写路径） ----------

    def create_task(
        self,
        *,
        title: str,
        course: str,
        due_at: str,
        priority: str,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """创建任务并回读数据库生成的真实记录。

        先按 dedup_key 查询；存在则抛 DuplicateTaskError。并发窗口由
        dedup_key UNIQUE 约束兜底，IntegrityError 时重新读取既有记录。
        """
        key = make_dedup_key(title, course, due_at)
        timestamp = created_at or _now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                f"SELECT {TASK_COLUMNS} FROM tasks WHERE dedup_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                raise DuplicateTaskError(dict(existing))
            try:
                cur = conn.execute(
                    """
                    INSERT INTO tasks (title, course, due_at, priority, status, created_at, dedup_key)
                    VALUES (?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (title, course, due_at, priority, timestamp, key),
                )
            except sqlite3.IntegrityError as exc:
                existing = conn.execute(
                    f"SELECT {TASK_COLUMNS} FROM tasks WHERE dedup_key = ?", (key,)
                ).fetchone()
                if existing is not None:
                    raise DuplicateTaskError(dict(existing)) from exc
                raise StoreError(f"任务写入失败：{exc}") from exc
            row = conn.execute(
                f"SELECT {TASK_COLUMNS} FROM tasks WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        if row is None:  # pragma: no cover - 正常路径不可能发生
            raise StoreError("任务写入后回读失败")
        return dict(row)

    # ---------- 初始化种子与统计 ----------

    def seed(
        self,
        assignments: Iterable[Mapping[str, Any]],
        tasks: Iterable[Mapping[str, Any]],
        *,
        created_at: str = "2026-11-06T09:00:00+08:00",
    ) -> dict[str, int]:
        """写入初始化样本（仅 scripts/init_db.py 使用）。空库时调用。"""
        assignment_count = 0
        task_count = 0
        with self._connect() as conn:
            for item in assignments:
                conn.execute(
                    "INSERT INTO assignments (course, title, due_at, status) VALUES (?, ?, ?, ?)",
                    (item["course"], item["title"], item["due_at"], item["status"]),
                )
                assignment_count += 1
        for item in tasks:
            task = self.create_task(
                title=item["title"],
                course=item["course"],
                due_at=item["due_at"],
                priority=item["priority"],
                created_at=created_at,
            )
            if item.get("status", "pending") == "done":
                with self._connect() as conn:
                    conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (task["id"],))
            task_count += 1
        return {"assignments": assignment_count, "tasks": task_count}

    def counts(self) -> dict[str, int]:
        with self._connect() as conn:
            a = conn.execute("SELECT COUNT(*) FROM assignments").fetchone()[0]
            t = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        return {"assignments": int(a), "tasks": int(t)}

    def is_empty(self) -> bool:
        counts = self.counts()
        return counts["assignments"] == 0 and counts["tasks"] == 0

    # ---------- 评估快照 ----------

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        """导出两表全量记录（按 id 排序），用于评估前后比对。"""
        with self._connect() as conn:
            assignments = [
                dict(row)
                for row in conn.execute(
                    f"SELECT {ASSIGNMENT_COLUMNS} FROM assignments ORDER BY id ASC"
                ).fetchall()
            ]
            tasks = [
                dict(row)
                for row in conn.execute(
                    f"SELECT {TASK_COLUMNS} FROM tasks ORDER BY id ASC"
                ).fetchall()
            ]
        return {"assignments": assignments, "tasks": tasks}
