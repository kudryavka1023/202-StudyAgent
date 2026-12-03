from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT  # noqa: F401  （确保项目根目录在 sys.path）

from config import (
    BUDGET_DEFAULTS,
    format_banner,
    load_settings,
    parse_faults,
    resolve_base_date,
    resolve_budget,
)


class BaseDateTests(unittest.TestCase):
    def test_config_value_wins(self):
        value, source, warning = resolve_base_date({"test_base_date": "2026-11-06"})
        self.assertEqual(value, date(2026, 11, 6))
        self.assertEqual(source, "config")
        self.assertIsNone(warning)

    def test_missing_falls_back_to_system_with_warning(self):
        value, source, warning = resolve_base_date({}, today=date(2026, 12, 3))
        self.assertEqual(value, date(2026, 12, 3))
        self.assertEqual(source, "system")
        self.assertIn("未设置 test_base_date", warning)

    def test_blank_falls_back(self):
        value, source, warning = resolve_base_date({"test_base_date": "  "}, today=date(2026, 12, 3))
        self.assertEqual(value, date(2026, 12, 3))
        self.assertEqual(source, "system")
        self.assertIsNotNone(warning)

    def test_invalid_falls_back_with_warning(self):
        value, source, warning = resolve_base_date({"test_base_date": "2026-02-30"}, today=date(2026, 12, 3))
        self.assertEqual(value, date(2026, 12, 3))
        self.assertEqual(source, "system_fallback")
        self.assertIn("不是合法", warning)

    def test_non_string_falls_back(self):
        value, source, warning = resolve_base_date({"test_base_date": 20261106}, today=date(2026, 12, 3))
        self.assertEqual(value, date(2026, 12, 3))
        self.assertEqual(source, "system_fallback")
        self.assertIn("类型非法", warning)


class BudgetTests(unittest.TestCase):
    def test_missing_uses_defaults_without_warning(self):
        values, sources, warnings = resolve_budget({})
        self.assertEqual(values, BUDGET_DEFAULTS)
        self.assertEqual(set(sources.values()), {"default"})
        self.assertEqual(warnings, [])

    def test_config_overrides(self):
        values, sources, warnings = resolve_budget(
            {"max_model_steps": 2, "max_tool_calls": 3, "max_session_turns": 4, "model_timeout_seconds": 1.5}
        )
        self.assertEqual(values["max_model_steps"], 2)
        self.assertEqual(values["max_tool_calls"], 3)
        self.assertEqual(values["max_session_turns"], 4)
        self.assertEqual(values["model_timeout_seconds"], 1.5)
        self.assertEqual(set(sources.values()), {"config"})
        self.assertEqual(warnings, [])

    def test_invalid_values_fall_back_with_warning(self):
        values, sources, warnings = resolve_budget(
            {
                "max_model_steps": 0,
                "max_tool_calls": "16",
                "max_session_turns": True,
                "model_timeout_seconds": -1,
            }
        )
        self.assertEqual(values, BUDGET_DEFAULTS)
        self.assertEqual(set(sources.values()), {"fallback"})
        self.assertEqual(len(warnings), 4)

    def test_bool_is_not_integer(self):
        values, sources, _ = resolve_budget({"max_model_steps": True})
        self.assertEqual(values["max_model_steps"], BUDGET_DEFAULTS["max_model_steps"])
        self.assertEqual(sources["max_model_steps"], "fallback")


class FaultTests(unittest.TestCase):
    def test_parse_valid(self):
        faults, warnings = parse_faults("get_assignments:timeout, create_task:db_error")
        self.assertEqual(faults, {"get_assignments": "timeout", "create_task": "error"})
        self.assertEqual(warnings, [])

    def test_parse_invalid(self):
        faults, warnings = parse_faults("get_assignments:boom,create_task,unknown:timeout")
        self.assertEqual(faults, {"unknown": "timeout"})
        self.assertEqual(len(warnings), 2)


class LoadSettingsTests(unittest.TestCase):
    def _write_config(self, tmp: Path, data: dict) -> Path:
        path = tmp / "config.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_full_load(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = self._write_config(
                tmp,
                {
                    "test_base_date": "2026-11-06",
                    "max_model_steps": 3,
                    "max_tool_calls": 5,
                    "max_session_turns": 7,
                    "model_timeout_seconds": 12,
                },
            )
            env = {"DEEPSEEK_API_KEY": "test-key", "MODEL_NAME": "test-model", "STUDYAGENT_FAULT": "get_tasks:timeout"}
            with mock.patch.dict(os.environ, env, clear=False):
                settings = load_settings(cfg, tmp / ".env")
            self.assertEqual(settings.base_date, date(2026, 11, 6))
            self.assertEqual(settings.base_date_source, "config")
            self.assertEqual(settings.max_model_steps, 3)
            self.assertEqual(settings.model_timeout_seconds, 12)
            self.assertEqual(settings.model_name, "test-model")
            self.assertTrue(settings.model_configured)
            self.assertEqual(settings.faults, {"get_tasks": "timeout"})
            self.assertEqual(settings.weekday_cn, "星期五")

    def test_missing_config_file_warns_and_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}, clear=False):
                settings = load_settings(tmp / "missing.json", tmp / ".env", today=date(2026, 12, 3))
            self.assertEqual(settings.base_date, date(2026, 12, 3))
            self.assertEqual(settings.base_date_source, "system")
            self.assertEqual(settings.max_model_steps, 6)
            self.assertFalse(settings.model_configured)
            self.assertTrue(any("未找到配置文件" in w for w in settings.warnings()))

    def test_malformed_config_file_warns(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = tmp / "config.json"
            cfg.write_text("{not json", encoding="utf-8")
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}, clear=False):
                settings = load_settings(cfg, tmp / ".env", today=date(2026, 12, 3))
            self.assertEqual(settings.base_date_source, "system")
            self.assertTrue(any("读取失败" in w for w in settings.warnings()))

    def test_public_does_not_expose_key(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = self._write_config(tmp, {"test_base_date": "2026-11-06"})
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "secret-key"}, clear=False):
                settings = load_settings(cfg, tmp / ".env")
            public = settings.public()
            self.assertNotIn("secret-key", json.dumps(public, ensure_ascii=False))
            self.assertTrue(public["model_configured"])
            banner = format_banner(settings)
            self.assertNotIn("secret-key", banner)

    def test_banner_contains_base_date_and_budget(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = self._write_config(tmp, {"test_base_date": "2026-11-06"})
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}, clear=False):
                settings = load_settings(cfg, tmp / ".env")
            banner = format_banner(settings)
            self.assertIn("2026-11-06", banner)
            self.assertIn("模型≤6 次", banner)


if __name__ == "__main__":
    unittest.main()
