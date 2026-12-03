"""异步版大模型客户端（httpx.AsyncClient）。

为什么单独写一份
----------------
`llm/chat.py` 与 `agent/llm.py` 是 urllib 的同步实现：一次生成要占住一个线程，
哪怕 90% 的时间在等 token。ASGI 版要真正吃到并发的甜头，生成这一段必须异步。

这里只做两件事，输入输出与同步版保持一致（messages 结构、usage 字段）：
- `chat_text(messages)` → {"text", "usage"};
- `stream_text_with_usage(messages)` → 逐段 {"type":"delta","text":...}，最后一段 {"type":"usage","usage":{...}}。

配置不另起一套：直接从 `llm.chat.ChatClient` 读 provider / base_url / model / api_key，
所以换 provider 只需要改环境变量，两边永远一致。
"""

from __future__ import annotations

import json
import logging

import httpx

from llm.chat import ChatClient, ChatError
from agent import config as agent_config

logger = logging.getLogger("MC_RAG")

# 同步客户端超时是 120 s（生成慢），异步沿用
DEFAULT_TIMEOUT = 120.0


class AsyncChat:
    def __init__(self, provider: str | None = None, api_key: str | None = None,
                 base_url: str | None = None, model: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT):
        # provider/model 与同步版同源：都从 agent.config 读，避免两套默认值漂移
        sync = ChatClient(provider=provider or agent_config.LLM_PROVIDER,
                          api_key=api_key,
                          base_url=base_url or (agent_config.LLM_BASE_URL or None),
                          model=model or (agent_config.LLM_MODEL or None))
        if not sync.api_key:
            raise ChatError("没有配置大模型 API key（DEEPSEEK_API_KEY / DASHSCOPE_API_KEY）")
        self.provider = sync.provider
        self.base_url = sync.base_url
        self.model = sync.model
        self.api_key = sync.api_key
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    # ---- 生命周期 ---------------------------------------------------------
    def client(self) -> httpx.AsyncClient:
        """一个进程一个连接池：keep-alive 才能复用 TCP/TLS，不然每问一次握手一次。"""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {self.api_key}",
                         "Content-Type": "application/json"},
                timeout=httpx.Timeout(self.timeout, connect=10.0),
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    # ---- 非流式 -----------------------------------------------------------
    async def chat_text(self, messages: list[dict], max_tokens: int = 1200,
                        temperature: float = 0.3) -> dict:
        payload = {"model": self.model, "messages": messages, "temperature": temperature,
                   "max_tokens": max_tokens, "stream": False}
        try:
            resp = await self.client().post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise ChatError(f"请求失败：{exc}") from exc
        if resp.status_code >= 400:
            raise ChatError(f"HTTP {resp.status_code}：{resp.text[:200]}")
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        return {
            "text": (choice.get("message") or {}).get("content") or "",
            "usage": data.get("usage") or {},
            "finish_reason": choice.get("finish_reason"),
            "model": data.get("model") or self.model,
        }

    # ---- 流式 -------------------------------------------------------------
    async def stream_text_with_usage(self, messages: list[dict], max_tokens: int = 1200,
                                     temperature: float = 0.3):
        payload = {"model": self.model, "messages": messages, "temperature": temperature,
                   "max_tokens": max_tokens, "stream": True,
                   "stream_options": {"include_usage": True}}
        try:
            async with self.client().stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise ChatError(f"HTTP {resp.status_code}：{body[:200].decode('utf-8', 'replace')}")
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        data = json.loads(chunk)
                    except json.JSONDecodeError:
                        continue
                    if data.get("usage"):
                        yield {"type": "usage", "usage": data["usage"]}
                    for choice in data.get("choices") or []:
                        piece = (choice.get("delta") or {}).get("content")
                        if piece:
                            yield {"type": "delta", "text": piece}
        except httpx.HTTPError as exc:
            raise ChatError(f"流式请求失败：{exc}") from exc


_SHARED: AsyncChat | None = None


def shared() -> AsyncChat:
    """进程内单例：连接池要复用才有意义。"""
    global _SHARED
    if _SHARED is None:
        _SHARED = AsyncChat()
    return _SHARED
