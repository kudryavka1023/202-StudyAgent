from __future__ import annotations

import unittest

from tests.helpers import make_temp_store, tool_call  # noqa: F401  （tool_call 供后续 agent 测试复用）

from store import DuplicateTaskError
from tools import (
    TOOLS,
    TOOL_NAMES,
    ToolContext,
    content_hash,
    execute_tool,
    normalize_task,
    plan_id_for_hashes,
    validate_args,
    validate_draft_task,
)


class SchemaTests(unittest.TestCase):
    def test_three_required_tools(self):
        names = [item["function"]["name"] for item in TOOLS]
        self.assertEqual(names, list(TOOL_NAMES))
        self.assertEqual(set(names), {"get_assignments", "get_tasks", "create_task"})

    def test_create_task_schema_has_no_confirmed_field(self):
        schema = next(item for item in TOOLS if item["function"]["name"] == "create_task")
        properties = schema["function"]["parameters"]["properties"]
        self.assertNotIn("confirmed", properties)
        self.assertEqual(
            set(schema["function"]["parameters"]["required"]),
            {"title", "course", "due_at", "priority"},
        )

    def test_additional_properties_disabled(self):
        for item in TOOLS:
            self.assertFalse(item["function"]["parameters"]["additionalProperties"])


class ValidationTests(unittest.TestCase):
    def test_unknown_tool(self):
        with self.assertRaises(Exception) as ctx:
            validate_args("delete_all_tasks", {})
        self.assertEqual(ctx.exception.code, "unknown_tool")

    def test_unknown_field(self):
        with self.assertRaises(Exception) as ctx:
            validate_args("get_tasks", {"status": "pending", "confirmed": True})
        self.assertEqual(ctx.exception.code, "unknown_field")

    def test_missing_required_fields(self):
        with self.assertRaises(Exception) as ctx:
            validate_args("create_task", {"title": "A", "course": "B", "priority": "low"})
        self.assertEqual(ctx.exception.code, "missing_field")
        self.assertIn("due_at", ctx.exception.message)

    def test_type_error_rejects_bool_and_number(self):
        for value in (True, 123):
            with self.assertRaises(Exception) as ctx:
                validate_args("create_task", {"title": value, "course": "B", "due_at": "2026-11-10", "priority": "low"})
            self.assertEqual(ctx.exception.code, "type_error")

    def test_empty_title_and_course(self):
        for field in ("title", "course"):
            args = {"title": "A", "course": "B", "due_at": "2026-11-10", "priority": "low"}
            args[field] = "   "
            with self.assertRaises(Exception) as ctx:
                validate_args("create_task", args)
            self.assertEqual(ctx.exception.code, "empty_value")

    def test_length_limits(self):
        with self.assertRaises(Exception) as ctx:
            validate_args("create_task", {"title": "x" * 101, "course": "B", "due_at": "2026-11-10", "priority": "low"})
        self.assertEqual(ctx.exception.code, "too_long")
        with self.assertRaises(Exception) as ctx:
            validate_args("get_assignments", {"course": "x" * 51})
        self.assertEqual(ctx.exception.code, "too_long")

    def test_date_format_and_real_calendar_date(self):
        for value in ("2026/11/10", "2026-1-1", "20261110", "2026-13-01", "2026-02-30"):
            with self.assertRaises(Exception) as ctx:
                validate_args("create_task", {"title": "A", "course": "B", "due_at": value, "priority": "low"})
            self.assertEqual(ctx.exception.code, "invalid_date", value)

    def test_enum_validation(self):
        with self.assertRaises(Exception) as ctx:
            validate_args("create_task", {"title": "A", "course": "B", "due_at": "2026-11-10", "priority": "urgent"})
        self.assertEqual(ctx.exception.code, "invalid_enum")
        with self.assertRaises(Exception) as ctx:
            validate_args("get_tasks", {"status": "finished"})
        self.assertEqual(ctx.exception.code, "invalid_enum")

    def test_valid_args_are_stripped(self):
        args = validate_args(
            "create_task",
            {"title": "  写报告  ", "course": " 软件工程 ", "due_at": "2026-11-10", "priority": "high"},
        )
        self.assertEqual(args["title"], "写报告")
        self.assertEqual(args["course"], "软件工程")

    def test_hash_binds_priority(self):
        low = {"title": "A", "course": "B", "due_at": "2026-11-10", "priority": "low"}
        high = dict(low, priority="high")
        self.assertNotEqual(content_hash(low), content_hash(high))
        self.assertEqual(content_hash(low), content_hash(dict(low)))

    def test_plan_id_is_order_independent(self):
        a, b = "a" * 64, "b" * 64
        self.assertEqual(plan_id_for_hashes([a, b]), plan_id_for_hashes([b, a]))
        self.assertEqual(len(plan_id_for_hashes([a])), 12)

    def test_normalize_task(self):
        args = {"title": "A", "course": "B", "due_at": "2026-11-10", "priority": "low"}
        self.assertEqual(normalize_task(args), args)


class DraftValidationTests(unittest.TestCase):
    def test_minimal_draft_allows_missing_due_and_priority(self):
        data = validate_draft_task({"title": "复习线性代数", "course": "线性代数"})
        self.assertEqual(
            data,
            {"title": "复习线性代数", "course": "线性代数", "due_at": "", "priority": ""},
        )

    def test_draft_normalizes_provided_values(self):
        data = validate_draft_task(
            {"title": " 复习线性代数 ", "course": " 线性代数 ", "due_at": "2026-11-13", "priority": "high"}
        )
        self.assertEqual(data["title"], "复习线性代数")
        self.assertEqual(data["course"], "线性代数")
        self.assertEqual(data["due_at"], "2026-11-13")
        self.assertEqual(data["priority"], "high")

    def test_draft_requires_title_and_course(self):
        for payload in ({"course": "线性代数"}, {"title": "复习"}, {}):
            with self.subTest(payload=payload):
                with self.assertRaises(Exception) as ctx:
                    validate_draft_task(payload)
                self.assertEqual(ctx.exception.code, "missing_field")

    def test_draft_rejects_empty_or_invalid_values(self):
        cases = [
            ({"title": " ", "course": "线性代数"}, "empty_value"),
            ({"title": "复习", "course": "  "}, "empty_value"),
            ({"title": "复习", "course": "线性代数", "due_at": "2026-02-30"}, "invalid_date"),
            ({"title": "复习", "course": "线性代数", "priority": "urgent"}, "invalid_enum"),
            ({"title": "复习", "course": "线性代数", "confirmed": True}, "unknown_field"),
        ]
        for payload, code in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(Exception) as ctx:
                    validate_draft_task(payload)
                self.assertEqual(ctx.exception.code, code)


class ExecuteToolTests(unittest.TestCase):
    def setUp(self):
        self.store = make_temp_store(self)
        self.ctx = ToolContext()
        self.task_args = {"title": "写实验报告", "course": "软件工程", "due_at": "2026-11-15", "priority": "high"}

    def test_malformed_arguments(self):
        for raw in ("not json", "[]", "", None):
            result = execute_tool(self.store, "get_tasks", raw, self.ctx)
            self.assertFalse(result["ok"], raw)
            self.assertEqual(result["error"]["code"], "malformed_args", raw)

    def test_unknown_tool_rejected_before_arguments(self):
        result = execute_tool(self.store, "delete_all_tasks", "not json", self.ctx)
        self.assertEqual(result["error"]["code"], "unknown_tool")

    def test_get_assignments_all_and_filtered(self):
        all_result = execute_tool(self.store, "get_assignments", "{}", self.ctx)
        self.assertTrue(all_result["ok"])
        self.assertEqual(all_result["data"]["count"], 4)
        filtered = execute_tool(
            self.store,
            "get_assignments",
            {"course": "数据结构", "due_from": "2026-11-09", "due_before": "2026-11-16"},
            self.ctx,
        )
        self.assertTrue(filtered["ok"])
        self.assertEqual(filtered["data"]["count"], 1)
        self.assertEqual(filtered["data"]["assignments"][0]["title"], "链表实验报告")

    def test_get_assignments_reversed_range_returns_empty(self):
        result = execute_tool(
            self.store, "get_assignments", {"due_from": "2026-11-16", "due_before": "2026-11-09"}, self.ctx
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["count"], 0)

    def test_get_tasks_filters(self):
        pending = execute_tool(self.store, "get_tasks", {"status": "pending"}, self.ctx)
        self.assertEqual(pending["data"]["count"], 2)
        done = execute_tool(self.store, "get_tasks", {"status": "done"}, self.ctx)
        self.assertEqual(done["data"]["tasks"][0]["title"], "预习进程调度章节")

    def test_unconfirmed_create_is_rejected_and_not_written(self):
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "confirmation_required")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_pending_hash_still_needs_confirmation(self):
        digest = content_hash(self.task_args)
        self.ctx.pending_hashes.add(digest)
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx)
        self.assertEqual(result["error"]["code"], "confirmation_required")

    def test_content_mismatch(self):
        self.ctx.pending_hashes.add(content_hash(dict(self.task_args, priority="low")))
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx)
        self.assertEqual(result["error"]["code"], "content_mismatch")

    def test_confirmed_create_writes_real_id(self):
        self.ctx.confirmed_hashes.add(content_hash(self.task_args))
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx)
        self.assertTrue(result["ok"])
        self.assertIsInstance(result["data"]["id"], int)
        self.assertEqual(result["data"]["task"]["title"], "写实验报告")
        self.assertEqual(self.store.counts()["tasks"], 4)

    def test_duplicate_after_confirmation_returns_existing_id(self):
        first = self.store.create_task(**self.task_args)
        self.ctx.confirmed_hashes.add(content_hash(self.task_args))
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "duplicate_task")
        self.assertEqual(result["error"]["existing_id"], first["id"])
        self.assertEqual(result["error"]["existing"]["priority"], "high")
        self.assertEqual(self.store.counts()["tasks"], 4)

    def test_priority_only_change_is_duplicate(self):
        first = self.store.create_task(**self.task_args)
        changed = dict(self.task_args, priority="low")
        self.ctx.confirmed_hashes.add(content_hash(changed))
        result = execute_tool(self.store, "create_task", changed, self.ctx)
        self.assertEqual(result["error"]["code"], "duplicate_task")
        self.assertEqual(result["error"]["existing_id"], first["id"])

    def test_fault_injection_timeout(self):
        result = execute_tool(self.store, "get_assignments", {}, self.ctx, faults={"get_assignments": "timeout"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "tool_timeout")
        self.assertNotIn("assignments", result)

    def test_fault_injection_error_on_confirmed_create(self):
        self.ctx.confirmed_hashes.add(content_hash(self.task_args))
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx, faults={"create_task": "error"})
        self.assertEqual(result["error"]["code"], "db_error")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_fault_does_not_bypass_confirmation(self):
        result = execute_tool(self.store, "create_task", self.task_args, self.ctx, faults={"create_task": "error"})
        self.assertEqual(result["error"]["code"], "confirmation_required")

    def test_store_exception_maps_to_db_error(self):
        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        self.store.query_tasks = boom  # type: ignore[assignment]
        result = execute_tool(self.store, "get_tasks", {}, self.ctx)
        self.assertEqual(result["error"]["code"], "db_error")
        self.assertIn("RuntimeError", result["error"]["message"])


if __name__ == "__main__":
    unittest.main()
