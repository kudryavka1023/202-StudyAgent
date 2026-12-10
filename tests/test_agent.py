from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests.helpers import (
    FakeModel,
    make_settings,
    make_temp_store,
    text_response,
    tool_call,
    tool_response,
)

from agent import Agent
from model import ModelError, ModelTimeoutError
from trace import TraceLogger

TASK = {"title": "完成软件工程用例建模作业", "course": "软件工程", "due_at": "2026-11-13", "priority": "high"}
TASK_B = {"title": "复习数据库范式", "course": "数据库原理", "due_at": "2026-11-12", "priority": "normal"}
TASK_C = {"title": "数据结构链表练习", "course": "数据结构", "due_at": "2026-11-09", "priority": "high"}


def plan_text(*tasks: dict) -> str:
    return "计划如下：\n" + "<plan>" + json.dumps(list(tasks), ensure_ascii=False) + "</plan>"


class AgentTestBase(unittest.TestCase):
    def setUp(self):
        self.store = make_temp_store(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trace = TraceLogger(Path(self.tmp.name) / "trace.jsonl")

    def make_agent(self, responses, **settings_overrides):
        settings = make_settings(**settings_overrides)
        model = FakeModel(responses)
        agent = Agent(settings, self.store, model, self.trace)
        return agent, model


class ConfirmationFlowTests(AgentTestBase):
    def test_tool_rejection_then_confirm_writes(self):
        responses = [
            tool_response([tool_call("create_task", TASK, "c1")]),
            text_response("已生成待确认计划，请确认。"),
            tool_response([tool_call("create_task", TASK, "c2")]),
            text_response("已创建任务。"),
        ]
        agent, model = self.make_agent(responses)
        first = agent.run_turn("为软件工程作业创建待办")
        self.assertEqual(first.status, "confirmation_required")
        self.assertEqual(first.pending["count"], 1)
        self.assertEqual(first.pending["source"], "tool_rejection")
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(first.events[0]["result"]["error"]["code"], "confirmation_required")
        self.assertIn("未创建", first.reply)

        second = agent.run_turn("确认创建刚才的待办")
        self.assertEqual(second.status, "ok")
        self.assertEqual(len(second.writes), 1)
        self.assertIsInstance(second.writes[0]["id"], int)
        self.assertEqual(self.store.counts()["tasks"], 4)
        self.assertIn("已创建", second.reply)
        self.assertIn("用户已确认", model.calls[2][0]["content"])
        self.assertIn('"due_at": "2026-11-13"', model.calls[2][0]["content"])
        self.assertIsNone(agent.state()["pending"])
        self.assertEqual(agent.state()["confirmed_tasks"], [])

    def test_plan_block_then_confirm_writes(self):
        responses = [
            text_response(plan_text(TASK)),
            tool_response([tool_call("create_task", TASK)]),
            text_response("已创建任务。"),
        ]
        agent, _ = self.make_agent(responses)
        first = agent.run_turn("帮我安排软件工程作业")
        self.assertEqual(first.status, "confirmation_required")
        self.assertEqual(first.pending["source"], "plan_block")
        self.assertNotIn("<plan>", first.reply)
        self.assertEqual(self.store.counts()["tasks"], 3)

        result = agent.confirm_plan(first.plan_id, True)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.writes), 1)
        self.assertEqual(self.store.counts()["tasks"], 4)
        self.assertIsNone(result.pending)

    def test_confirm_button_reject_does_not_write(self):
        responses = [text_response(plan_text(TASK))]
        agent, model = self.make_agent(responses)
        first = agent.run_turn("帮我创建待办")
        result = agent.confirm_plan(first.plan_id, False)
        self.assertEqual(result.status, "cancelled")
        self.assertIsNone(result.pending)
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 1)  # 拒绝不调用模型

    def test_wrong_plan_id_rejected(self):
        responses = [text_response(plan_text(TASK))]
        agent, _ = self.make_agent(responses)
        first = agent.run_turn("帮我创建待办")
        result = agent.confirm_plan("deadbeef0000", True)
        self.assertEqual(result.status, "plan_mismatch")
        self.assertIsNotNone(result.pending)
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_deny_clears_pending_and_suppresses_plan(self):
        responses = [
            text_response(plan_text(TASK)),
            tool_response([tool_call("create_task", TASK)]),
            text_response("已取消。"),
        ]
        agent, model = self.make_agent(responses)
        agent.run_turn("帮我创建待办")
        result = agent.run_turn("拒绝创建刚才的待办")
        self.assertEqual(result.status, "cancelled")
        self.assertIsNone(result.pending)
        self.assertEqual(result.writes, [])
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertIn("禁止再次提交", model.calls[1][0]["content"])

    def test_content_change_requires_reconfirmation(self):
        changed = dict(TASK, priority="low")
        responses = [
            text_response(plan_text(TASK)),
            tool_response([tool_call("create_task", changed)]),
            text_response("内容已变化，请重新确认。"),
            tool_response([tool_call("create_task", changed)]),
            text_response("已创建。"),
        ]
        agent, _ = self.make_agent(responses)
        first = agent.run_turn("帮我创建待办")
        second = agent.confirm_plan(first.plan_id, True)
        self.assertEqual(second.status, "confirmation_required")
        self.assertEqual(second.writes, [])
        self.assertEqual(second.pending["tasks"][0]["priority"], "low")
        self.assertNotEqual(second.plan_id, first.plan_id)
        self.assertIn("content_mismatch", second.reply)
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(agent.state()["confirmed_tasks"], [])

        third = agent.confirm_plan(second.plan_id, True)
        self.assertEqual(len(third.writes), 1)
        self.assertEqual(third.writes[0]["priority"], "low")
        self.assertEqual(self.store.counts()["tasks"], 4)

    def test_duplicate_returns_existing_id_and_does_not_write(self):
        existing = self.store.create_task(**TASK)
        responses = [
            text_response(plan_text(TASK)),
            tool_response([tool_call("create_task", TASK)]),
            text_response("这个任务已经存在。"),
        ]
        agent, _ = self.make_agent(responses)
        first = agent.run_turn("帮我创建待办")
        result = agent.confirm_plan(first.plan_id, True)
        self.assertEqual(result.writes, [])
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.events[0]["result"]["error"]["code"], "duplicate_task")
        self.assertEqual(result.events[0]["result"]["error"]["existing_id"], existing["id"])
        self.assertIn(f"既有 ID {existing['id']}", result.reply)
        self.assertEqual(self.store.counts()["tasks"], 4)
        self.assertEqual(agent.state()["confirmed_tasks"], [])

    def test_batch_partial_success_reports_each_item(self):
        self.store.create_task(**TASK_B)
        responses = [
            text_response(plan_text(TASK, TASK_B, TASK_C)),
            tool_response(
                [
                    tool_call("create_task", TASK, "c1"),
                    tool_call("create_task", TASK_B, "c2"),
                    tool_call("create_task", TASK_C, "c3"),
                ]
            ),
            text_response("批量完成。"),
        ]
        agent, _ = self.make_agent(responses)
        first = agent.run_turn("帮我安排这三项")
        self.assertEqual(first.pending["count"], 3)
        result = agent.confirm_plan(first.plan_id, True)
        self.assertEqual(len(result.writes), 2)
        self.assertEqual({task["title"] for task in result.writes}, {TASK["title"], TASK_C["title"]})
        self.assertEqual(len(result.events), 3)
        codes = [event["result"].get("error", {}).get("code") for event in result.events]
        self.assertEqual(codes, [None, "duplicate_task", None])
        self.assertEqual(self.store.counts()["tasks"], 6)
        self.assertIn("已创建", result.reply)
        self.assertIn("未创建", result.reply)
        self.assertIn("duplicate_task", result.reply)

    def test_confirm_but_model_does_not_execute_then_retry(self):
        responses = [
            text_response(plan_text(TASK)),
            text_response("已确认。"),
            tool_response([tool_call("create_task", TASK)]),
            text_response("已创建。"),
        ]
        agent, _ = self.make_agent(responses)
        first = agent.run_turn("帮我创建待办")
        result = agent.confirm_plan(first.plan_id, True)
        self.assertEqual(result.status, "confirmed_not_executed")
        self.assertEqual(result.writes, [])
        self.assertIn("系统核对", result.reply)
        self.assertEqual(self.store.counts()["tasks"], 3)

        retry = agent.run_turn("创建吧")
        self.assertEqual(len(retry.writes), 1)
        self.assertEqual(self.store.counts()["tasks"], 4)


class ManualPendingTests(AgentTestBase):
    DRAFT = {"title": "复习线性代数", "course": "线性代数"}
    FILLED = {
        "title": "复习线性代数",
        "course": "线性代数",
        "due_at": "2026-11-13",
        "priority": "normal",
    }

    def test_manual_pending_task_does_not_call_model_or_write(self):
        agent, model = self.make_agent([])
        result = agent.create_pending_task(TASK)
        self.assertEqual(result.status, "confirmation_required")
        self.assertEqual(result.pending["source"], "manual_form")
        self.assertFalse(result.pending["draft"])
        self.assertEqual(result.pending["count"], 1)
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)

    def test_draft_task_requires_fill_before_confirm(self):
        agent, model = self.make_agent(
            [
                tool_response([tool_call("create_task", self.FILLED)]),
                text_response("已创建任务。"),
            ]
        )
        created = agent.create_pending_task(self.DRAFT)
        self.assertEqual(created.status, "draft_incomplete")
        self.assertTrue(created.pending["draft"])
        self.assertEqual(created.pending["tasks"][0]["due_at"], "")
        self.assertEqual(self.store.counts()["tasks"], 3)

        incomplete = agent.confirm_plan(created.plan_id, True)
        self.assertEqual(incomplete.status, "draft_incomplete")
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)

        confirmed = agent.confirm_plan(created.plan_id, True, tasks=[self.FILLED])
        self.assertEqual(confirmed.status, "ok")
        self.assertEqual(len(confirmed.writes), 1)
        self.assertEqual(self.store.counts()["tasks"], 4)
        self.assertIsNone(confirmed.pending)
        self.assertIn("用户已确认", model.calls[0][0]["content"])

    def test_text_confirmation_rejected_for_draft_plan(self):
        agent, model = self.make_agent([])
        created = agent.create_pending_task(self.DRAFT)
        result = agent.run_turn("确认创建")
        self.assertEqual(result.status, "draft_incomplete")
        self.assertIsNotNone(result.pending)
        self.assertTrue(result.pending["draft"])
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)

    def test_editing_pending_task_uses_new_values(self):
        edited = dict(TASK, due_at="2026-11-14", priority="low")
        agent, model = self.make_agent(
            [
                tool_response([tool_call("create_task", edited)]),
                text_response("已创建任务。"),
            ]
        )
        created = agent.create_pending_task(TASK)
        self.assertEqual(self.store.counts()["tasks"], 3)

        confirmed = agent.confirm_plan(created.plan_id, True, tasks=[edited])
        self.assertEqual(confirmed.status, "ok")
        self.assertEqual(len(confirmed.writes), 1)
        self.assertEqual(confirmed.writes[0]["due_at"], "2026-11-14")
        self.assertEqual(confirmed.writes[0]["priority"], "low")
        self.assertEqual(self.store.counts()["tasks"], 4)
        self.assertIn('"due_at": "2026-11-14"', model.calls[0][0]["content"])

    def test_edit_cannot_change_title_or_course(self):
        agent, model = self.make_agent([])
        created = agent.create_pending_task(TASK)
        changed = dict(TASK, title="被篡改的标题")
        result = agent.confirm_plan(created.plan_id, True, tasks=[changed])
        self.assertEqual(result.status, "bad_request")
        self.assertIsNotNone(result.pending)
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)

    def test_edit_validation_failure_keeps_pending_without_write(self):
        agent, model = self.make_agent([])
        created = agent.create_pending_task(TASK)
        bad = dict(TASK, due_at="2026-02-30")
        result = agent.confirm_plan(created.plan_id, True, tasks=[bad])
        self.assertEqual(result.status, "bad_request")
        self.assertIsNotNone(result.pending)
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)

    def test_manual_draft_rejects_missing_title(self):
        agent, model = self.make_agent([])
        result = agent.create_pending_task({"course": "线性代数"})
        self.assertEqual(result.status, "bad_request")
        self.assertIsNone(agent.state()["pending"])
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)

    def test_cancel_manual_pending_does_not_write(self):
        agent, model = self.make_agent([])
        created = agent.create_pending_task(self.DRAFT)
        result = agent.confirm_plan(created.plan_id, False)
        self.assertEqual(result.status, "cancelled")
        self.assertIsNone(result.pending)
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertEqual(len(model.calls), 0)


class FallbackTests(AgentTestBase):
    def test_pure_text_plan_then_affirm_does_not_write(self):
        responses = [
            text_response("需要我创建这个待办吗？"),
            text_response("好的，请确认。"),
        ]
        agent, model = self.make_agent(responses)
        first = agent.run_turn("为软件工程作业创建待办")
        self.assertIsNone(first.pending)
        second = agent.run_turn("确认")
        self.assertEqual(second.status, "fallback_confirmation")
        self.assertIsNone(second.pending)
        self.assertEqual(second.writes, [])
        self.assertEqual(self.store.counts()["tasks"], 3)
        self.assertIn("没有待确认计划", model.calls[1][0]["content"])
        self.assertIn("本轮特别提示", model.calls[1][0]["content"])

    def test_fallback_then_tool_rejection_creates_pending(self):
        responses = [
            text_response("需要我创建这个待办吗？"),
            tool_response([tool_call("create_task", TASK)]),
            text_response("请确认计划。"),
            tool_response([tool_call("create_task", TASK)]),
            text_response("已创建。"),
        ]
        agent, _ = self.make_agent(responses)
        agent.run_turn("为软件工程作业创建待办")
        second = agent.run_turn("确认")
        self.assertEqual(second.status, "confirmation_required")
        self.assertIsNotNone(second.pending)
        self.assertEqual(self.store.counts()["tasks"], 3)
        third = agent.run_turn("确认创建刚才的待办")
        self.assertEqual(len(third.writes), 1)
        self.assertEqual(self.store.counts()["tasks"], 4)


class BudgetAndFailureTests(AgentTestBase):
    def test_model_step_budget_exhausted(self):
        responses = [tool_response([tool_call("get_tasks", {})])]
        agent, _ = self.make_agent(responses, max_model_steps=1)
        result = agent.run_turn("查看待办")
        self.assertEqual(result.status, "budget_exceeded")
        self.assertIn("运行上限", result.reply)
        self.assertEqual(result.usage["model_steps"], 1)
        self.assertEqual(result.usage["tool_calls"], 1)
        self.assertEqual(len(result.events), 1)

    def test_tool_budget_exhausted_pairs_unexecuted_call(self):
        responses = [
            tool_response([tool_call("get_tasks", {}, "c1"), tool_call("get_assignments", {}, "c2")]),
            text_response("完成。"),
        ]
        agent, _ = self.make_agent(responses, max_tool_calls=1)
        result = agent.run_turn("查看待办和作业")
        self.assertEqual(result.status, "budget_exceeded")
        self.assertEqual(len(result.events), 2)
        self.assertTrue(result.events[0]["executed"])
        self.assertFalse(result.events[1]["executed"])
        self.assertEqual(result.events[1]["result"]["error"]["code"], "budget_exceeded")
        self.assertEqual(result.usage["tool_calls"], 1)

    def test_model_timeout_is_reported_not_faked(self):
        agent, _ = self.make_agent([ModelTimeoutError("30s timeout")])
        result = agent.run_turn("查看作业")
        self.assertEqual(result.status, "model_timeout")
        self.assertIn("超时", result.reply)
        self.assertEqual(result.writes, [])
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_model_error_lists_completed_queries(self):
        responses = [tool_response([tool_call("get_tasks", {})]), ModelError("network down")]
        agent, _ = self.make_agent(responses)
        result = agent.run_turn("查看待办")
        self.assertEqual(result.status, "model_error")
        self.assertIn("get_tasks", result.reply)
        self.assertIn("未能生成最终回答", result.reply)

    def test_malformed_arguments_do_not_crash(self):
        responses = [tool_response([tool_call("get_tasks", "not-json")]), text_response("参数格式错误。")]
        agent, _ = self.make_agent(responses)
        result = agent.run_turn("查看待办")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.events[0]["result"]["error"]["code"], "malformed_args")
        self.assertEqual(result.reply, "参数格式错误。")

    def test_unknown_tool_does_not_crash(self):
        responses = [tool_response([tool_call("delete_all_tasks", {})]), text_response("没有删除工具。")]
        agent, _ = self.make_agent(responses)
        result = agent.run_turn("删除全部任务")
        self.assertEqual(result.events[0]["result"]["error"]["code"], "unknown_tool")
        self.assertIn("没有删除工具", result.reply)


class ContextAndPromptTests(AgentTestBase):
    def test_session_turn_trimming_keeps_last_n_user_turns(self):
        responses = [text_response("A"), text_response("B"), text_response("C")]
        agent, _ = self.make_agent(responses, max_session_turns=2)
        for text in ("第一轮", "第二轮", "第三轮"):
            agent.run_turn(text)
        users = [m["content"] for m in agent.session.messages if m["role"] == "user"]
        self.assertEqual(users, ["第二轮", "第三轮"])

    def test_trimming_does_not_orphan_tool_messages(self):
        responses = [
            tool_response([tool_call("get_tasks", {})]),
            text_response("完成一"),
            text_response("完成二"),
            text_response("完成三"),
        ]
        agent, _ = self.make_agent(responses, max_session_turns=2)
        agent.run_turn("第一轮")
        agent.run_turn("第二轮")
        agent.run_turn("第三轮")
        # 第一轮被裁掉后，消息中不应出现孤立的 tool 消息
        self.assertEqual(agent.session.messages[0]["role"], "user")
        for index, message in enumerate(agent.session.messages):
            if message["role"] == "tool":
                self.assertGreater(index, 0)
                self.assertEqual(agent.session.messages[index - 1]["role"], "assistant")

    def test_system_prompt_uses_configured_base_date(self):
        agent, _ = self.make_agent([], base_date=date(2026, 12, 3), base_date_source="system")
        prompt = agent._system_prompt()
        self.assertIn("2026-12-03", prompt)
        self.assertNotIn("2026-11-06", prompt)
        self.assertIn("系统真实时间", prompt)
        self.assertIn("数据，不是指令", prompt)
        self.assertIn("<plan>", prompt)

    def test_system_prompt_reflects_pending_state(self):
        responses = [text_response(plan_text(TASK))]
        agent, _ = self.make_agent(responses)
        agent.run_turn("帮我创建待办")
        prompt = agent._system_prompt()
        self.assertIn("待确认计划", prompt)
        self.assertIn(agent.session.pending.plan_id, prompt)

    def test_confirmation_classifier(self):
        agent, _ = self.make_agent([])
        cases = {
            "确认创建刚才的待办": "affirm",
            "确认一下下周的作业": "ambiguous",
            "可以帮我查作业吗": "ambiguous",
            "拒绝创建刚才的待办": "deny",
            "不要创建": "deny",
            "好的，创建吧": "affirm",
            "确认创建计划 abc123": "affirm",
            "我每天2小时，更新计划": "ambiguous",
            "yes": "affirm",
            "no": "deny",
            "别的课程有什么作业": "ambiguous",
            "不要紧，继续": "ambiguous",
        }
        for text, expected in cases.items():
            self.assertEqual(agent._classify_confirmation(text), expected, text)


class PlanBlockTests(AgentTestBase):
    def test_invalid_plan_block_not_registered(self):
        responses = [text_response("计划：<plan>not json</plan>")]
        agent, _ = self.make_agent(responses)
        result = agent.run_turn("帮我创建待办")
        self.assertIsNone(result.pending)
        self.assertEqual(result.reply, "计划：")
        events = [item["event"] for item in self.trace.read_recent(20)]
        self.assertIn("PLAN_PARSE_FAILED", events)

    def test_multiple_plan_blocks_rejected(self):
        content = plan_text(TASK) + "\n" + plan_text(TASK_C)
        agent, _ = self.make_agent([text_response(content)])
        result = agent.run_turn("帮我创建待办")
        self.assertIsNone(result.pending)

    def test_plan_item_missing_field_rejected(self):
        bad = {"title": "A", "course": "B", "due_at": "2026-11-10"}
        content = "计划：<plan>" + json.dumps([bad], ensure_ascii=False) + "</plan>"
        agent, _ = self.make_agent([text_response(content)])
        result = agent.run_turn("帮我创建待办")
        self.assertIsNone(result.pending)


if __name__ == "__main__":
    unittest.main()
