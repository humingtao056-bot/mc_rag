"""LLM 对话客户端（OpenAI 兼容 /chat/completions），只用标准库。

DeepSeek 与阿里百炼都提供 OpenAI 兼容接口，差别只在 base_url + 模型名 + key 的环境变量，
所以用一个类 + 预设表覆盖两边；换供应商只改 ``provider``。
"""

from __future__ import annotations

import http.client
import json
import os
import random
import time
import urllib.error
import urllib.request

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}

# provider -> (base_url, 默认模型, 读取 key 的环境变量)
PROVIDERS: dict[str, tuple[str, str, str]] = {
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat", "DEEPSEEK_API_KEY"),
    "dashscope": (
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen-plus",
        "DASHSCOPE_API_KEY",
    ),
}


class ChatError(RuntimeError):
    pass


class ChatClient:
    def __init__(
        self,
        provider: str = "deepseek",
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 120.0,
        retries: int = 4,
        temperature: float = 0.2,
    ) -> None:
        if provider not in PROVIDERS:
            raise ChatError(f"未知 provider：{provider}（可选 {', '.join(PROVIDERS)}）")
        default_url, default_model, key_env = PROVIDERS[provider]
        self.provider = provider
        self.base_url = (base_url or default_url).rstrip("/")
        self.model = model or default_model
        self.api_key = api_key or os.environ.get(key_env) or ""
        self.timeout = timeout
        self.retries = retries
        self.temperature = temperature
        if not self.api_key:
            raise ChatError(f"没有 API key：请设置环境变量 {key_env} 或用 --api-key 传入")

    # ---- HTTP -------------------------------------------------------------
    def _post(self, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        url = f"{self.base_url}/chat/completions"
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:400]
                last = ChatError(f"HTTP {exc.code}：{detail}")
                if exc.code not in RETRY_STATUS:
                    raise last from exc
            except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
                last = ChatError(f"请求失败（{type(exc).__name__}）：{exc}")
            if attempt < self.retries:
                time.sleep(min(2**attempt + random.uniform(0, 0.5), 20))
        raise last or ChatError("请求失败")

    # ---- 对外 -------------------------------------------------------------
    def chat(
        self,
        messages: list[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        """返回 ``{"text", "usage", "finish_reason", "model"}``。"""
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "stream": False,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        data = self._post(payload)
        choices = data.get("choices") or []
        if not choices:
            raise ChatError(f"响应里没有 choices：{json.dumps(data, ensure_ascii=False)[:300]}")
        message = choices[0].get("message") or {}
        return {
            "text": (message.get("content") or "").strip(),
            "usage": data.get("usage") or {},
            "finish_reason": choices[0].get("finish_reason"),
            "model": data.get("model") or self.model,
        }
