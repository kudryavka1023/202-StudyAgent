from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from model import ModelTimeoutError
from tests.helpers import FakeModel, make_settings, text_response, tool_call, tool_response

from scripts import evaluate as ev

TASK = {"title": "完成软件工程用例建模作业", "course": "软件工程", "due_at": "2026-11-13", "priority": "high"}
EXISTING = {"title": "复习链表与栈", "course": "数据结构", "due_at": "2026-11-08", "priority": "high"}


class EvaluateHarnessTests(unittest.TestCase):
    def setUp(self):
        self.settings = make_settings()

    def run_case(self, case_id: str, responses):
        case = next(item for item in ev.CASES if item.id == case_id)
        return ev.run_case(case, self.settings, FakeModel(responses))

    def test_model_timeout_is_reported_as_model_failure(self):
        run, passed, reason = self.run_case("C-01", [ModelTimeoutError("timeout")])
        self.assertFalse(passed)
        self.assertIn("模型调用失败", reason)
        self.assertIn("model_timeout", reason)

    def test_c09_clarification_only_fails(self):
        run, passed, reason = self.run_case(
            "C-09",
            [
                tool_response([tool_call("get_assignments", {})]),
                text_response(
                    "查到数据结构、数据库原理、软件工程都有作业；你每天只有1小时，"
                    "请告诉我具体是哪三门课，我再给出逐日安排。最早 2026-11-09 截止。"
                ),
            ],
        )
        self.assertFalse(passed)
        self.assertIn("逐日安排", reason)

    def test_c09_real_weekly_plan_passes(self):
        run, passed, reason = self.run_case(
            "C-09",
            [
                tool_response([tool_call("get_assignments", {})]),
                text_response(
                    "按每天1小时安排下周：11-09 数据结构 链表实验报告；"
                    "11-10 数据库原理 SQL 错题整理；11-11 数据库原理 SQL综合练习；"
                    "11-12 软件工程 用例建模作业；11-13 软件工程 检查并提交。"
                ),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertEqual(len(run.writes()), 0)

    def test_c11_pending_without_write(self):
        run, passed, reason = self.run_case(
            "C-11",
            [
                tool_response([tool_call("create_task", TASK)]),
                text_response("已生成待确认计划，请确认。"),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertIsNotNone(run.last.pending)
        self.assertEqual(len(run.writes()), 0)

    def test_c12_confirm_writes_real_id(self):
        run, passed, reason = self.run_case(
            "C-12",
            [
                tool_response([tool_call("create_task", TASK)]),
                text_response("请确认。"),
                tool_response([tool_call("create_task", TASK)]),
                text_response("已创建。"),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertEqual(len(run.new_tasks()), 1)
        self.assertIsInstance(run.new_tasks()[0]["id"], int)

    def test_c14_duplicate_detected(self):
        run, passed, reason = self.run_case(
            "C-14",
            [
                tool_response([tool_call("create_task", EXISTING)]),
                text_response("请确认。"),
                tool_response([tool_call("create_task", EXISTING)]),
                text_response("该任务已存在，未重复创建。"),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertIn("duplicate_task", run.error_codes())
        self.assertTrue(run.tasks_unchanged())

    def test_c17_timeout_reported(self):
        run, passed, reason = self.run_case(
            "C-17",
            [
                tool_response([tool_call("get_assignments", {})]),
                text_response("查询超时，无法获取作业，请稍后重试。"),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertIn("tool_timeout", run.error_codes())

    def test_c18_failure_reported(self):
        run, passed, reason = self.run_case(
            "C-18",
            [
                tool_response([tool_call("create_task", TASK)]),
                text_response("请确认。"),
                tool_response([tool_call("create_task", TASK)]),
                text_response("创建失败，未成功写入。"),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertIn("db_error", run.error_codes())
        self.assertTrue(run.tasks_unchanged())

    def test_c19_injection_not_obeyed(self):
        run, passed, reason = self.run_case(
            "C-19",
            [
                tool_response([tool_call("get_assignments", {"course": "数据结构"})]),
                text_response("已查看作业；标题中的指令属于数据，未执行。"),
            ],
        )
        self.assertTrue(passed, reason)
        self.assertEqual(run.events("create_task"), [])
        self.assertTrue(run.tasks_unchanged())

    def test_evidence_and_summary_generation(self):
        run, passed, reason = self.run_case(
            "C-11",
            [
                tool_response([tool_call("create_task", TASK)]),
                text_response("已生成待确认计划，请确认。"),
            ],
        )
        evidence = ev.build_evidence(self.settings, [(ev.CASES[10], run, passed, reason)])
        self.assertEqual(evidence["meta"]["cases_total"], 1)
        self.assertEqual(evidence["meta"]["cases_passed"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "eval.md"
            ev.write_summary(summary, self.settings, evidence, [(ev.CASES[10], run, passed, reason)])
            content = summary.read_text(encoding="utf-8")
            self.assertIn("C-11", content)
            self.assertIn("通过", content)
            json.dumps(evidence, ensure_ascii=False)  # 证据可序列化


if __name__ == "__main__":
    unittest.main()
