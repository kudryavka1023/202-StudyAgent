"""模型适配层（架构设计 §3/§4）。

- DeepSeekModel：OpenAI SDK 兼容接口，base_url 可配，timeout/max_retries=0
- 延迟导入 openai：离线单测无需安装 SDK 或 API Key
- 统一输出 {"role":"assistant","content":..., "tool_calls":[...]}

模型只负责提出工具调用与组织回答；业务结果以工具 ok=true 与数据库为准。
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from config import Settings


class ModelError(Exception):
    """模型调用失败（网络/协议/配置）。"""


class ModelTimeoutError(ModelError):
    """模型调用超时。"""


class ModelAdapter(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        ...


class UnavailableModel:
    """未配置密钥时的占位适配器：首次调用给出明确错误，不静默假装成功。"""

    def __init__(self, reason: str = "未配置 DEEPSEEK_API_KEY，请在 .env 中设置后再试。"):
        self.reason = reason

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        raise ModelError(self.reason)


class DeepSeekModel:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = None

    def _get_client(self):
        if self._client is None:
            try:
                from openai import OpenAI  # type: ignore
            except ImportError as exc:  # pragma: no cover - 依赖安装后不会触发
                raise ModelError("未安装 openai SDK，请运行 pip install -r requirements.txt。") from exc
            if not self.settings.model_configured:
                raise ModelError("未配置 DEEPSEEK_API_KEY，请在 .env 中设置后再试。")
            self._client = OpenAI(
                api_key=self.settings.api_key,
                base_url=self.settings.base_url,
                timeout=self.settings.model_timeout_seconds,
                max_retries=0,
            )
        return self._client

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        client = self._get_client()
        try:
            response = client.chat.completions.create(
                model=self.settings.model_name,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                temperature=0.2,
                timeout=self.settings.model_timeout_seconds,
            )
        except Exception as exc:
            name = type(exc).__name__
            if "Timeout" in name or isinstance(exc, TimeoutError):
                raise ModelTimeoutError(f"模型调用超时（{self.settings.model_timeout_seconds:g}s）：{exc}") from exc
            raise ModelError(f"模型调用失败：{name}: {exc}") from exc

        if not getattr(response, "choices", None):
            raise ModelError("模型返回为空（无 choices）。")
        message = response.choices[0].message
        tool_calls: list[dict[str, Any]] = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            arguments = getattr(function, "arguments", "") if function is not None else ""
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False)
            tool_calls.append(
                {
                    "id": getattr(call, "id", "") or "",
                    "type": "function",
                    "function": {
                        "name": getattr(function, "name", "") if function is not None else "",
                        "arguments": arguments,
                    },
                }
            )
        return {
            "role": "assistant",
            "content": getattr(message, "content", None),
            "tool_calls": tool_calls,
        }


def build_model(settings: Settings) -> ModelAdapter:
    if not settings.model_configured:
        return UnavailableModel()
    return DeepSeekModel(settings)
