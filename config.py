"""StudyAgent 配置加载。

职责（架构设计 §3/§7）：
- .env：API 密钥、模型名、接口地址（不入库、不入仓）
- config.json：测试基准日 + 运行预算（可提交，不含密钥）
- 基准日：配置优先；缺失/非法回退系统真实时间（UTC+8），醒目警告但不中断
- 运行预算：键缺失 -> 定稿默认值；非法 -> 警告 + 回退默认（REV-05）

本模块不依赖任何第三方库；python-dotenv 存在时自动加载 .env，
不存在时静默跳过（便于无依赖的离线测试）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = ROOT / "config.json"
DEFAULT_ENV_PATH = ROOT / ".env"
DEFAULT_DB_PATH = ROOT / "data" / "studyagent.db"
DEFAULT_TRACE_PATH = ROOT / "logs" / "trace.jsonl"
BEIJING = timezone(timedelta(hours=8))

# 定稿默认值（架构设计 §1；REV-05 允许 config.json 覆盖）
BUDGET_DEFAULTS: dict[str, float] = {
    "max_model_steps": 6,
    "max_tool_calls": 16,
    "max_session_turns": 12,
    "model_timeout_seconds": 30,
}
BUDGET_KEYS = tuple(BUDGET_DEFAULTS)

# 仅用于测试/评估的故障注入（环境变量，不写入 config.json）
FAULT_MODES = {"timeout", "error", "db_error"}

WEEKDAY_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def _now_beijing() -> date:
    return datetime.now(BEIJING).date()


def _read_json_config(path: Path) -> tuple[dict[str, Any], str | None]:
    """读取 config.json；文件缺失/损坏时返回空配置并给出警告。"""
    if not path.exists():
        return {}, f"未找到配置文件 {path.name}，运行预算使用默认值；基准日回退系统时间。"
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        return {}, f"配置文件 {path.name} 读取失败（{exc}），运行预算使用默认值；基准日回退系统时间。"
    if not isinstance(data, dict):
        return {}, f"配置文件 {path.name} 顶层不是 JSON 对象，已忽略；使用默认值。"
    return data, None


def resolve_base_date(
    config: Mapping[str, Any],
    *,
    today: date | None = None,
) -> tuple[date, str, str | None]:
    """解析基准日。

    返回 (base_date, source, warning)：
    - source = "config"：使用 config.json 的 test_base_date
    - source = "system"：字段缺失/为空，回退系统真实时间（UTC+8）
    - source = "system_fallback"：字段非法，警告后回退系统时间
    """
    fallback = today or _now_beijing()
    raw = config.get("test_base_date")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return (
            fallback,
            "system",
            f"config.json 未设置 test_base_date，已回退系统真实时间 {fallback.isoformat()}（UTC+8）。"
            "日期敏感用例（C-02/08/09/10 等）的判据可能失效，评估总结必须标注。",
        )
    if not isinstance(raw, str):
        return (
            fallback,
            "system_fallback",
            f"test_base_date 类型非法（{type(raw).__name__}），已回退系统真实时间 {fallback.isoformat()}。",
        )
    try:
        parsed = date.fromisoformat(raw.strip())
    except ValueError:
        return (
            fallback,
            "system_fallback",
            f"test_base_date={raw!r} 不是合法的 YYYY-MM-DD 日期，已回退系统真实时间 {fallback.isoformat()}。",
        )
    return parsed, "config", None


def resolve_budget(
    config: Mapping[str, Any],
) -> tuple[dict[str, float], dict[str, str], list[str]]:
    """解析运行预算，返回 (values, sources, warnings)。

    - 键缺失：default
    - 合法值：config（整数键要求正整数；超时要求正数）
    - 非法值：fallback（警告 + 默认值）
    """
    values: dict[str, float] = {}
    sources: dict[str, str] = {}
    warnings: list[str] = []
    for key, default in BUDGET_DEFAULTS.items():
        if key not in config:
            values[key] = default
            sources[key] = "default"
            continue
        raw = config[key]
        if key == "model_timeout_seconds":
            valid = isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0
        else:
            valid = isinstance(raw, int) and not isinstance(raw, bool) and raw > 0
        if valid:
            values[key] = raw
            sources[key] = "config"
        else:
            values[key] = default
            sources[key] = "fallback"
            warnings.append(
                f"config.json 中 {key}={raw!r} 非法（要求"
                + ("正数" if key == "model_timeout_seconds" else "正整数")
                + f"），已回退默认值 {default}。"
            )
    return values, sources, warnings


def parse_faults(raw: str | None) -> tuple[dict[str, str], list[str]]:
    """解析 STUDYAGENT_FAULT，例如 "get_assignments:timeout,create_task:error"。"""
    faults: dict[str, str] = {}
    warnings: list[str] = []
    if not raw:
        return faults, warnings
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" not in item:
            warnings.append(f"STUDYAGENT_FAULT 项 {item!r} 缺少 ':'，已忽略。")
            continue
        tool, mode = (part.strip() for part in item.split(":", 1))
        if not tool or mode not in FAULT_MODES:
            warnings.append(f"STUDYAGENT_FAULT 项 {item!r} 不合法，已忽略（模式：timeout/error）。")
            continue
        faults[tool] = "error" if mode == "db_error" else mode
    return faults, warnings


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    try:
        from dotenv import load_dotenv  # type: ignore
    except ImportError:
        return
    load_dotenv(path, override=False)


@dataclass
class Settings:
    base_date: date
    base_date_source: str
    base_date_warning: str | None
    max_model_steps: int = int(BUDGET_DEFAULTS["max_model_steps"])
    max_tool_calls: int = int(BUDGET_DEFAULTS["max_tool_calls"])
    max_session_turns: int = int(BUDGET_DEFAULTS["max_session_turns"])
    model_timeout_seconds: float = BUDGET_DEFAULTS["model_timeout_seconds"]
    budget_source: dict[str, str] = field(default_factory=dict)
    budget_warnings: list[str] = field(default_factory=list)
    api_key: str | None = None
    model_name: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com"
    db_path: Path = DEFAULT_DB_PATH
    trace_path: Path = DEFAULT_TRACE_PATH
    faults: dict[str, str] = field(default_factory=dict)
    config_path: Path = DEFAULT_CONFIG_PATH

    @property
    def model_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip() and self.api_key != "replace_with_your_key")

    @property
    def weekday_cn(self) -> str:
        return WEEKDAY_CN[self.base_date.weekday()]

    def budget_public(self) -> dict[str, Any]:
        return {
            "max_model_steps": self.max_model_steps,
            "max_tool_calls": self.max_tool_calls,
            "max_session_turns": self.max_session_turns,
            "model_timeout_seconds": self.model_timeout_seconds,
            "source": dict(self.budget_source),
            "warnings": list(self.budget_warnings),
        }

    def public(self, *, include_paths: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "base_date": self.base_date.isoformat(),
            "base_date_source": self.base_date_source,
            "base_date_warning": self.base_date_warning,
            "budget": self.budget_public(),
            "model": self.model_name,
            "model_configured": self.model_configured,
            "faults": dict(self.faults),
        }
        if include_paths:
            data["db_path"] = str(self.db_path)
            data["trace_path"] = str(self.trace_path)
            data["config_path"] = str(self.config_path)
        return data

    def warnings(self) -> list[str]:
        items: list[str] = []
        if self.base_date_warning:
            items.append(self.base_date_warning)
        items.extend(self.budget_warnings)
        return items


def load_settings(
    config_path: str | Path | None = None,
    env_path: str | Path | None = None,
    *,
    today: date | None = None,
) -> Settings:
    """从 .env 与 config.json 组装 Settings（启动时调用一次，重启生效）。"""
    cfg_path = Path(config_path).expanduser() if config_path else DEFAULT_CONFIG_PATH
    env_file = Path(env_path).expanduser() if env_path else DEFAULT_ENV_PATH
    _load_dotenv(env_file)

    config, config_warning = _read_json_config(cfg_path)
    base_date, source, base_warning = resolve_base_date(config, today=today)
    budget, budget_sources, budget_warnings = resolve_budget(config)
    faults, fault_warnings = parse_faults(os.getenv("STUDYAGENT_FAULT"))
    if config_warning:
        budget_warnings.insert(0, config_warning)
    budget_warnings.extend(fault_warnings)

    db_raw = os.getenv("STUDYAGENT_DB", "").strip()
    trace_raw = os.getenv("STUDYAGENT_TRACE", "").strip()
    db_path = Path(db_raw).expanduser() if db_raw else DEFAULT_DB_PATH
    trace_path = Path(trace_raw).expanduser() if trace_raw else DEFAULT_TRACE_PATH
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    if not trace_path.is_absolute():
        trace_path = ROOT / trace_path

    return Settings(
        base_date=base_date,
        base_date_source=source,
        base_date_warning=base_warning,
        max_model_steps=int(budget["max_model_steps"]),
        max_tool_calls=int(budget["max_tool_calls"]),
        max_session_turns=int(budget["max_session_turns"]),
        model_timeout_seconds=float(budget["model_timeout_seconds"]),
        budget_source=budget_sources,
        budget_warnings=budget_warnings,
        api_key=os.getenv("DEEPSEEK_API_KEY"),
        model_name=os.getenv("MODEL_NAME", "deepseek-flash"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        db_path=db_path,
        trace_path=trace_path,
        faults=faults,
        config_path=cfg_path,
    )


def format_banner(settings: Settings) -> str:
    """启动横幅（基准日与预算来源必须醒目，答辩可解释）。"""
    lines = [
        "=" * 64,
        "StudyAgent 启动",
        f"基准日：{settings.base_date.isoformat()}（{settings.weekday_cn}）  来源：{settings.base_date_source}",
        "运行预算："
        f"模型≤{settings.max_model_steps} 次 / 工具≤{settings.max_tool_calls} 次 / "
        f"会话≤{settings.max_session_turns} 轮 / 超时 {settings.model_timeout_seconds:g}s",
        f"模型：{settings.model_name}  已配置密钥：{'是' if settings.model_configured else '否'}",
        f"数据库：{settings.db_path}",
        f"轨迹：{settings.trace_path}",
        "=" * 64,
    ]
    for warning in settings.warnings():
        lines.insert(-1, f"[警告] {warning}")
    if settings.faults:
        lines.insert(-1, f"[故障注入] {settings.faults}（仅用于 C-17/C-18 演示，正式评估须关闭）")
    return "\n".join(lines)
