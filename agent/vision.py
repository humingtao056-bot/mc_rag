"""图片理解（可选）：把帖子里的图片转成一句描述，喂给审核 agent。

为什么需要：审核要判断"帖子是否与 Minecraft 相关"，纯文字帖好办，但一张截图可能承载
主要信息（比如一张崩溃弹窗、一张红石电路）。这里走 OpenAI 兼容的多模态接口
（默认阿里百炼 `qwen-vl-max`，和 embedding 用同一个 key），失败就返回空串——
审核退回"只看文字"，不影响发帖。

配置：`MC_RAG_VISION_MODEL`（默认 qwen-vl-max）、`MC_RAG_VISION_BASE_URL`
（默认 `https://dashscope.aliyuncs.com/compatible-mode/v1`）、`DASHSCOPE_API_KEY`。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

logger = logging.getLogger("MC_RAG")

DEFAULT_BASE_URL = os.environ.get(
    "MC_RAG_VISION_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
)
DEFAULT_MODEL = os.environ.get("MC_RAG_VISION_MODEL", "qwen-vl-max")

PROMPT = (
    "这是一张 Minecraft 玩家发帖时附的图片。请用一句中文（不超过 60 字）客观描述图片内容，"
    "并判断它是否与 Minecraft 游戏相关（红石、建筑、模组、光影、崩溃报错截图等）。"
    '只输出 JSON：{"caption": "...", "minecraft_related": true, "reason": "..."}'
)


class VisionError(RuntimeError):
    pass


def _api_key() -> str:
    return os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("MC_RAG_VISION_KEY") or ""


def available() -> bool:
    return bool(_api_key())


def describe(path: str | Path, timeout: float = 40.0, retries: int = 2) -> dict:
    """返回 {"caption","minecraft_related","reason"}；失败抛 VisionError。"""
    key = _api_key()
    if not key:
        raise VisionError("没有 DASHSCOPE_API_KEY，无法做图片理解")
    file_path = Path(path)
    if not file_path.exists():
        raise VisionError(f"图片不存在：{file_path}")
    suffix = file_path.suffix.lower().lstrip(".") or "png"
    b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
    payload = {
        "model": DEFAULT_MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/{suffix};base64,{b64}"}},
                    {"type": "text", "text": PROMPT},
                ],
            }
        ],
        "temperature": 0,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            f"{DEFAULT_BASE_URL.rstrip('/')}/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
        try:
            started = time.perf_counter()
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 固定域名
                data = json.loads(resp.read().decode("utf-8"))
            text = (data["choices"][0]["message"].get("content") or "").strip()
            logger.info("图片理解完成：%d 字，%.2fs", len(text), time.perf_counter() - started)
            return _parse(text)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            last_error = VisionError(f"HTTP {exc.code}: {detail}")
        except Exception as exc:  # noqa: BLE001 - 网络抖动统一重试
            last_error = VisionError(f"{type(exc).__name__}: {exc}")
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise last_error or VisionError("图片理解失败")


def _parse(text: str) -> dict:
    import re

    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            return {
                "caption": str(data.get("caption") or "").strip()[:200],
                "minecraft_related": bool(data.get("minecraft_related")),
                "reason": str(data.get("reason") or "").strip()[:200],
            }
        except ValueError:
            pass
    return {"caption": text[:200], "minecraft_related": False, "reason": "模型未按 JSON 输出"}
