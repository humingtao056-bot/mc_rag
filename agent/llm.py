"""Agent 用的 LLM 封装：复用 llm/chat.py 的 ChatClient，补上流式与 JSON 输出。

流式走 OpenAI 兼容的 ``stream: true``，按 SSE 行解析 ``data: {...}``；DeepSeek 与
百炼格式一致。流式只在"生成答案"这一步用，路由/裁判这类短调用仍走非流式。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from agent import config
from llm.chat import ChatClient, ChatError

__all__ = ["ChatClient", "ChatError", "make_client", "chat_text", "chat_json", "stream_text"]


def make_client(provider: str | None = None, model: str | None = None, temperature: float | None = None) -> ChatClient:
    return ChatClient(
        provider=provider or config.LLM_PROVIDER,
        model=model or (config.LLM_MODEL or None),
        temperature=config.LLM_TEMPERATURE if temperature is None else temperature,
        # LLM_BASE_URL 用来指向自建/本地兼容网关（压测用的假模型桩也走这条）
        base_url=(config.LLM_BASE_URL or None),
    )


def chat_text(messages: list[dict], client: ChatClient | None = None, max_tokens: int | None = None) -> dict:
    cli = client or make_client()
    return cli.chat(messages, max_tokens=max_tokens or config.LLM_MAX_TOKENS)


_JSON_OBJECT = re.compile(r"\{.*\}", re.S)


def chat_tools(
    messages: list[dict],
    client: ChatClient | None = None,
    tools: list[dict] | None = None,
    tool_choice: str = "auto",
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> dict:
    """带 function calling 的一轮对话。

    返回 ``{"text", "tool_calls", "usage", "finish_reason", "message"}``；
    ``tool_calls`` 是 OpenAI 格式（每项含 ``id`` / ``function.name`` / ``function.arguments``），
    空列表表示模型决定直接回答。
    """
    cli = client or make_client()
    payload: dict = {
        "model": cli.model,
        "messages": messages,
        "temperature": cli.temperature if temperature is None else temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
    if max_tokens:
        payload["max_tokens"] = max_tokens
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{cli.base_url}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cli.api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=cli.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise ChatError(f"HTTP {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ChatError(f"工具调用请求失败（{type(exc).__name__}）：{exc}") from exc

    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    return {
        "text": message.get("content") or "",
        "tool_calls": message.get("tool_calls") or [],
        "message": message,
        "usage": data.get("usage") or {},
        "finish_reason": choice.get("finish_reason") or "",
    }


def chat_json(messages: list[dict], client: ChatClient | None = None, max_tokens: int = 600) -> dict:
    """要求模型只输出 JSON 对象；解析失败时退回正则抠第一个 ``{...}``。"""
    cli = client or make_client(temperature=0.0)
    payload = list(messages)
    payload[-1] = {"role": payload[-1]["role"], "content": payload[-1]["content"] + "\n\n只输出 JSON 对象，不要解释。"}
    result = cli.chat(payload, temperature=0.0, max_tokens=max_tokens)
    text = (result.get("text") or "").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = _JSON_OBJECT.search(text)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    raise ChatError(f"模型没有返回合法 JSON：{text[:200]}")


def stream_text(messages: list[dict], client: ChatClient | None = None, max_tokens: int | None = None):
    """逐段 yield 文本增量；结束时 yield 一个 ``{"usage": ...}`` 之外的哨兵由调用方处理。

    这里只 yield 字符串，usage 通过生成器 ``StopIteration.value`` 拿不到，
    所以调用方若需要 usage，用 ``stream_text_with_usage``。
    """
    for event in stream_text_with_usage(messages, client, max_tokens):
        if event["type"] == "delta":
            yield event["text"]


def stream_text_with_usage(messages: list[dict], client: ChatClient | None = None, max_tokens: int | None = None):
    cli = client or make_client()
    payload = {
        "model": cli.model,
        "messages": messages,
        "temperature": cli.temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{cli.base_url}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cli.api_key}",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    usage: dict = {}
    try:
        resp = urllib.request.urlopen(req, timeout=cli.timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise ChatError(f"HTTP {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ChatError(f"流式请求失败（{type(exc).__name__}）：{exc}") from exc

    try:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                piece = (choice.get("delta") or {}).get("content")
                if piece:
                    yield {"type": "delta", "text": piece}
    finally:
        resp.close()
    yield {"type": "usage", "usage": usage}
