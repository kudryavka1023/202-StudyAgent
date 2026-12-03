from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from tests.helpers import SEED_ASSIGNMENTS, SEED_TASKS, make_temp_store

from store import DuplicateTaskError, Store, make_dedup_key


class StoreQueryTests(unittest.TestCase):
    def setUp(self):
        self.store = make_temp_store(self)

    def test_counts_and_snapshot(self):
        self.assertEqual(self.store.counts(), {"assignments": 4, "tasks": 3})
        snap = self.store.snapshot()
        self.assertEqual(len(snap["assignments"]), 4)
        self.assertEqual(len(snap["tasks"]), 3)
        self.assertEqual([row["id"] for row in snap["tasks"]], [1, 2, 3])

    def test_query_all_assignments_sorted_by_due(self):
        rows = self.store.query_assignments()
        self.assertEqual([row["due_at"] for row in rows], ["2026-11-09", "2026-11-11", "2026-11-13", "2026-11-20"])

    def test_course_filter(self):
        rows = self.store.query_assignments(course="数据结构")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "链表实验报告")
        self.assertEqual(self.store.query_assignments(course="量子编程"), [])

    def test_due_range_is_lower_inclusive_upper_exclusive(self):
        rows = self.store.query_assignments(due_from="2026-11-09", due_before="2026-11-16")
        self.assertEqual([row["course"] for row in rows], ["数据结构", "数据库原理", "软件工程"])
        # 上界当天不包含
        self.assertEqual(self.store.query_assignments(due_before="2026-11-09"), [])
        # 下界当天包含
        self.assertEqual(len(self.store.query_assignments(due_from="2026-11-09")), 4)
        # 空区间返回空集而非报错
        self.assertEqual(self.store.query_assignments(due_from="2026-11-16", due_before="2026-11-09"), [])

    def test_combined_course_and_range(self):
        rows = self.store.query_assignments(course="数据库原理", due_from="2026-11-09", due_before="2026-11-16")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "SQL综合练习")

    def test_task_status_and_course_filters(self):
        pending = self.store.query_tasks(status="pending")
        self.assertEqual({row["title"] for row in pending}, {"复习链表与栈", "SQL 错题整理"})
        done = self.store.query_tasks(status="done")
        self.assertEqual([row["title"] for row in done], ["预习进程调度章节"])
        self.assertEqual([row["title"] for row in self.store.query_tasks(course="操作系统")], ["预习进程调度章节"])
        self.assertEqual(self.store.query_tasks(course="量子编程"), [])

    def test_task_order_pending_first_then_due(self):
        rows = self.store.query_tasks()
        self.assertEqual([row["status"] for row in rows], ["pending", "pending", "done"])
        self.assertEqual([row["due_at"] for row in rows], ["2026-11-08", "2026-11-10", "2026-11-07"])


class StoreCreateTests(unittest.TestCase):
    def setUp(self):
        self.store = make_temp_store(self, seed=False)

    def test_create_returns_real_id_and_readback(self):
        task = self.store.create_task(
            title="写实验报告", course="软件工程", due_at="2026-11-15", priority="high"
        )
        self.assertIsInstance(task["id"], int)
        self.assertEqual(task["title"], "写实验报告")
        self.assertEqual(task["status"], "pending")
        self.assertTrue(task["created_at"])
        self.assertEqual(self.store.query_tasks()[0], task)

    def test_duplicate_exact(self):
        first = self.store.create_task(title="A", course="B", due_at="2026-11-10", priority="low")
        with self.assertRaises(DuplicateTaskError) as ctx:
            self.store.create_task(title="A", course="B", due_at="2026-11-10", priority="low")
        self.assertEqual(ctx.exception.existing["id"], first["id"])
        self.assertEqual(self.store.counts()["tasks"], 1)

    def test_duplicate_ignores_priority(self):
        first = self.store.create_task(title="A", course="B", due_at="2026-11-10", priority="low")
        with self.assertRaises(DuplicateTaskError) as ctx:
            self.store.create_task(title="A", course="B", due_at="2026-11-10", priority="high")
        self.assertEqual(ctx.exception.existing["id"], first["id"])
        self.assertEqual(ctx.exception.existing["priority"], "low")

    def test_duplicate_normalizes_whitespace_and_case(self):
        first = self.store.create_task(title="Review Lists", course="Data Structures", due_at="2026-11-10", priority="low")
        with self.assertRaises(DuplicateTaskError) as ctx:
            self.store.create_task(title="  review   lists ", course=" data  structures ", due_at=" 2026-11-10 ", priority="normal")
        self.assertEqual(ctx.exception.existing["id"], first["id"])

    def test_database_unique_constraint_backstop(self):
        self.store.create_task(title="A", course="B", due_at="2026-11-10", priority="low")
        key = make_dedup_key("A", "B", "2026-11-10")
        conn = sqlite3.connect(str(self.store.db_path))
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO tasks (title, course, due_at, priority, status, created_at, dedup_key)"
                    " VALUES ('A','B','2026-11-10','high','pending','x',?)",
                    (key,),
                )
            conn.rollback()
        finally:
            conn.close()

    def test_seed_is_idempotent_when_called_on_empty_db(self):
        counts = self.store.seed(SEED_ASSIGNMENTS, SEED_TASKS)
        self.assertEqual(counts, {"assignments": 4, "tasks": 3})
        self.assertEqual(self.store.counts(), {"assignments": 4, "tasks": 3})

    def test_missing_parent_directory_is_created(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "nested" / "deeper" / "study.db"
            store = Store(db)
            self.assertTrue(db.exists())
            self.assertEqual(store.counts(), {"assignments": 0, "tasks": 0})


if __name__ == "__main__":
    unittest.main()
