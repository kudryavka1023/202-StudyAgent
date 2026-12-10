from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import FakeModel, make_settings, make_temp_store, text_response, tool_call, tool_response

from config import Settings
from model import UnavailableModel
from trace import TraceLogger
from webapp import create_app

TASK = {"title": "完成软件工程用例建模作业", "course": "软件工程", "due_at": "2026-11-13", "priority": "high"}


def plan_text(*tasks: dict) -> str:
    return "计划如下：<plan>" + json.dumps(list(tasks), ensure_ascii=False) + "</plan>"


class WebAppTestBase(unittest.TestCase):
    def setUp(self):
        self.store = make_temp_store(self)
        self.settings = make_settings()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trace = TraceLogger(Path(self.tmp.name) / "trace.jsonl")

    def make_client(self, responses, settings=None, model=None):
        model = model or FakeModel(responses)
        app = create_app(settings or self.settings, self.store, model, self.trace)
        app.config.update(TESTING=True)
        return app.test_client(), app


class HealthAndStaticTests(WebAppTestBase):
    def test_health(self):
        client, _ = self.make_client([])
        response = client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["base_date"], "2026-11-06")
        self.assertEqual(data["counts"], {"assignments": 4, "tasks": 3})
        self.assertTrue(data["model_configured"])
        self.assertNotIn("api_key", json.dumps(data))
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_index_page(self):
        client, _ = self.make_client([])
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("StudyAgent", response.get_data(as_text=True))
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src", response.headers["Content-Security-Policy"])

    def test_unknown_api_returns_json_404(self):
        client, _ = self.make_client([])
        response = client.get("/api/nope")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"]["code"], "not_found")


class ChatTests(WebAppTestBase):
    def test_empty_message_rejected(self):
        client, _ = self.make_client([])
        response = client.post("/api/chat", json={"message": "  "})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "bad_request")

    def test_chat_plan_then_confirm_writes(self):
        responses = [
            text_response(plan_text(TASK)),
            tool_response([tool_call("create_task", TASK)]),
            text_response("已创建任务。"),
        ]
        client, _ = self.make_client(responses)
        response = client.post("/api/chat", json={"message": "帮我创建待办"})
        self.assertEqual(response.status_code, 200)
        result = response.get_json()["result"]
        self.assertEqual(result["status"], "confirmation_required")
        plan_id = result["plan_id"]
        self.assertEqual(self.store.counts()["tasks"], 3)

        confirm = client.post("/api/confirm", json={"plan_id": plan_id, "approve": True})
        self.assertEqual(confirm.status_code, 200)
        payload = confirm.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["result"]["writes"]), 1)
        self.assertEqual(self.store.counts()["tasks"], 4)
        self.assertIsNone(payload["result"]["pending"])

    def test_confirm_reject_does_not_write(self):
        client, _ = self.make_client([text_response(plan_text(TASK))])
        first = client.post("/api/chat", json={"message": "帮我创建待办"}).get_json()["result"]
        response = client.post("/api/confirm", json={"plan_id": first["plan_id"], "approve": False})
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["status"], "cancelled")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_confirm_wrong_plan_id(self):
        client, _ = self.make_client([text_response(plan_text(TASK))])
        first = client.post("/api/chat", json={"message": "帮我创建待办"}).get_json()["result"]
        response = client.post("/api/confirm", json={"plan_id": "deadbeef0000", "approve": True})
        payload = response.get_json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["result"]["status"], "plan_mismatch")

    def test_confirm_invalid_body(self):
        client, _ = self.make_client([])
        response = client.post("/api/confirm", json={"plan_id": "x", "approve": "yes"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "bad_request")

    def test_reset_clears_session_not_database(self):
        client, _ = self.make_client([text_response(plan_text(TASK))])
        client.post("/api/chat", json={"message": "帮我创建待办"})
        health = client.get("/api/health").get_json()
        self.assertIsNotNone(health["session"]["pending"])
        response = client.post("/api/reset", json={})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        health = client.get("/api/health").get_json()
        self.assertIsNone(health["session"]["pending"])
        self.assertEqual(health["counts"]["tasks"], 3)

    def test_trace_endpoint_has_tool_events(self):
        responses = [tool_response([tool_call("get_tasks", {})]), text_response("查询完成。")]
        client, _ = self.make_client(responses)
        client.post("/api/chat", json={"message": "查看待办"})
        data = client.get("/api/trace?limit=20").get_json()
        self.assertTrue(data["ok"])
        events = [item["event"] for item in data["events"]]
        self.assertIn("tool_call", events)
        self.assertIn("turn_summary", events)

    def test_model_not_configured_returns_honest_error(self):
        settings = make_settings(api_key="")
        client, _ = self.make_client([], settings=settings, model=UnavailableModel())
        health = client.get("/api/health").get_json()
        self.assertFalse(health["model_configured"])
        response = client.post("/api/chat", json={"message": "查看待办"})
        self.assertEqual(response.status_code, 200)
        result = response.get_json()["result"]
        self.assertEqual(result["status"], "model_error")
        self.assertIn("DEEPSEEK_API_KEY", result["reply"])

    def test_chat_json_is_utf8(self):
        client, _ = self.make_client([text_response("你好，世界")])
        response = client.post("/api/chat", json={"message": "你好"})
        self.assertIn("你好，世界", response.get_data(as_text=True))


class ManualTaskApiTests(WebAppTestBase):
    DRAFT = {"title": "复习线性代数", "course": "线性代数"}
    FILLED = {
        "title": "复习线性代数",
        "course": "线性代数",
        "due_at": "2026-11-13",
        "priority": "normal",
    }

    def test_draft_task_returns_pending_without_write(self):
        client, _ = self.make_client([])
        response = client.post("/api/tasks/draft", json=TASK)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        pending = data["result"]["pending"]
        self.assertEqual(pending["source"], "manual_form")
        self.assertFalse(pending["draft"])
        self.assertEqual(pending["count"], 1)
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_draft_task_can_omit_due_and_priority(self):
        client, _ = self.make_client([])
        response = client.post("/api/tasks/draft", json=self.DRAFT)
        self.assertEqual(response.status_code, 200)
        pending = response.get_json()["result"]["pending"]
        self.assertTrue(pending["draft"])
        self.assertEqual(pending["tasks"][0]["due_at"], "")
        self.assertEqual(pending["tasks"][0]["priority"], "")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_confirm_draft_with_filled_tasks_writes(self):
        responses = [
            tool_response([tool_call("create_task", self.FILLED)]),
            text_response("已创建任务。"),
        ]
        client, _ = self.make_client(responses)
        draft = client.post("/api/tasks/draft", json=self.DRAFT).get_json()["result"]
        response = client.post(
            "/api/confirm",
            json={"plan_id": draft["plan_id"], "approve": True, "tasks": [self.FILLED]},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["result"]["writes"]), 1)
        self.assertEqual(self.store.counts()["tasks"], 4)

    def test_confirm_draft_without_tasks_is_rejected(self):
        client, _ = self.make_client([])
        draft = client.post("/api/tasks/draft", json=self.DRAFT).get_json()["result"]
        response = client.post(
            "/api/confirm",
            json={"plan_id": draft["plan_id"], "approve": True},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["result"]["status"], "draft_incomplete")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_confirm_edits_normal_pending_task(self):
        edited = dict(TASK, due_at="2026-11-14", priority="low")
        responses = [
            tool_response([tool_call("create_task", edited)]),
            text_response("已创建任务。"),
        ]
        client, _ = self.make_client(responses)
        pending = client.post("/api/tasks/draft", json=TASK).get_json()["result"]
        response = client.post(
            "/api/confirm",
            json={"plan_id": pending["plan_id"], "approve": True, "tasks": [edited]},
        )
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["writes"][0]["due_at"], "2026-11-14")
        self.assertEqual(payload["result"]["writes"][0]["priority"], "low")
        self.assertEqual(self.store.counts()["tasks"], 4)

    def test_invalid_draft_task_rejected(self):
        client, _ = self.make_client([])
        response = client.post("/api/tasks/draft", json={"course": "线性代数"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "invalid_task")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_confirm_rejects_non_array_tasks(self):
        client, _ = self.make_client([])
        draft = client.post("/api/tasks/draft", json=TASK).get_json()["result"]
        response = client.post(
            "/api/confirm",
            json={"plan_id": draft["plan_id"], "approve": True, "tasks": "bad"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "bad_request")
        self.assertEqual(self.store.counts()["tasks"], 3)

    def test_cancel_manual_pending_does_not_write(self):
        client, _ = self.make_client([])
        draft = client.post("/api/tasks/draft", json=self.DRAFT).get_json()["result"]
        response = client.post(
            "/api/confirm",
            json={"plan_id": draft["plan_id"], "approve": False},
        )
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["status"], "cancelled")
        self.assertEqual(self.store.counts()["tasks"], 3)


class ConfigApiTests(WebAppTestBase):
    def setUp(self):
        super().setUp()
        self.config_path = Path(self.tmp.name) / "config.json"
        self.settings = make_settings(config_path=self.config_path)

    def test_get_config_missing_file_returns_effective_values(self):
        client, _ = self.make_client([])
        response = client.get("/api/config")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["exists"])
        self.assertEqual(data["values"]["test_base_date"], "")
        self.assertEqual(data["values"]["max_model_steps"], 6)
        self.assertEqual(data["effective"]["base_date"], "2026-11-06")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("api_key", json.dumps(data))

    def test_post_config_writes_values_and_preserves_unknown_keys(self):
        self.config_path.write_text(
            json.dumps({"test_base_date": "2026-11-06", "custom_key": "keep"}, ensure_ascii=False),
            encoding="utf-8",
        )
        client, _ = self.make_client([])
        response = client.post(
            "/api/config",
            json={
                "test_base_date": "2026-11-10",
                "max_model_steps": 8,
                "max_tool_calls": 20,
                "max_session_turns": 15,
                "model_timeout_seconds": 60,
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["restart_required"])
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["test_base_date"], "2026-11-10")
        self.assertEqual(saved["max_model_steps"], 8)
        self.assertEqual(saved["max_tool_calls"], 20)
        self.assertEqual(saved["max_session_turns"], 15)
        self.assertEqual(saved["model_timeout_seconds"], 60)
        self.assertEqual(saved["custom_key"], "keep")

    def test_post_config_empty_base_date_removes_key(self):
        self.config_path.write_text(
            json.dumps({"test_base_date": "2026-11-06", "max_model_steps": 6}),
            encoding="utf-8",
        )
        client, _ = self.make_client([])
        response = client.post("/api/config", json={"test_base_date": "  "})
        self.assertEqual(response.status_code, 200)
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertNotIn("test_base_date", saved)
        self.assertEqual(saved["max_model_steps"], 6)

    def test_post_config_rebuilds_corrupted_file(self):
        self.config_path.write_text("{not valid json", encoding="utf-8")
        client, _ = self.make_client([])
        response = client.post("/api/config", json={"max_model_steps": 7})
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["warnings"])
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"max_model_steps": 7})

    def test_post_config_rejects_invalid_values(self):
        invalid_payloads = [
            {},
            {"unknown_key": 1},
            {"test_base_date": "2026-13-40"},
            {"test_base_date": 20261106},
            {"max_model_steps": 0},
            {"max_model_steps": 1.5},
            {"max_model_steps": "6"},
            {"max_tool_calls": 1001},
            {"model_timeout_seconds": 0},
            {"model_timeout_seconds": 601},
        ]
        client, _ = self.make_client([])
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                response = client.post("/api/config", json=payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json()["error"]["code"], "invalid_config")
        self.assertFalse(self.config_path.exists())


if __name__ == "__main__":
    unittest.main()
