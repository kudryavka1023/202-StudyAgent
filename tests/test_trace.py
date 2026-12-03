from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT  # noqa: F401

from trace import TraceLogger


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "logs" / "trace.jsonl"
        self.trace = TraceLogger(self.path)

    def test_log_call_and_read(self):
        self.trace.log_call(
            turn_id="s1-1",
            step=1,
            tool="get_tasks",
            args={},
            result={"ok": True, "data": {"tasks": [], "count": 0}},
            duration_ms=1.234,
            base_date="2026-11-06",
            base_date_source="config",
        )
        items = self.trace.read_recent()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["event"], "tool_call")
        self.assertEqual(item["tool"], "get_tasks")
        self.assertTrue(item["ok"])
        self.assertEqual(item["base_date"], "2026-11-06")
        self.assertIn("ts", item)

    def test_confirmation_and_turn_summary(self):
        self.trace.log_confirmation("PENDING", plan_id="abc", source="plan_block", count=2)
        self.trace.log_turn(
            turn_id="s1-1",
            session_id="s1",
            model_steps=2,
            tool_calls=1,
            status="confirmation_required",
            budget={"max_model_steps": 6},
            base_date="2026-11-06",
            base_date_source="config",
        )
        items = self.trace.read_recent()
        self.assertEqual([item["event"] for item in items], ["PENDING", "turn_summary"])
        self.assertEqual(items[0]["pending_source"], "plan_block")
        self.assertEqual(items[1]["status"], "confirmation_required")

    def test_limit_and_malformed_lines(self):
        for index in range(5):
            self.trace.log_confirmation("EVENT", plan_id=str(index))
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write("not json\n")
        items = self.trace.read_recent(3)
        self.assertEqual(len(items), 3)
        self.assertEqual([item["plan_id"] for item in items], ["2", "3", "4"])

    def test_none_path_is_noop(self):
        trace = TraceLogger(None)
        trace.log_confirmation("EVENT")
        self.assertEqual(trace.read_recent(), [])

    def test_jsonl_is_utf8(self):
        self.trace.log_confirmation("PENDING", detail="中文内容")
        raw = self.path.read_text(encoding="utf-8")
        self.assertIn("中文内容", raw)
        self.assertEqual(json.loads(raw.strip())["event"], "PENDING")


if __name__ == "__main__":
    unittest.main()
