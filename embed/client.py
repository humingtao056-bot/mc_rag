"""OpenAI 兼容的 Embeddings 客户端（纯标准库，urllib 实现）。

之所以自己写而不是用 ``openai`` / ``sentence-transformers``：这台机器上
``pip install`` 会报 ACL 权限错误（无法安装任何第三方包），而几乎所有国内外的
向量模型服务（阿里百炼 DashScope、硅基流动、智谱、OpenAI、以及本地的
Ollama / Xinference / TEI / vLLM）都提供 OpenAI 兼容的
``POST {base_url}/embeddings`` 接口，用 urllib 调一下就够。

接口约定::

    POST {base_url}/embeddings
    Authorization: Bearer {api_key}
    {"model": "...", "input": ["文本1", "文本2"], "encoding_format": "float"}

    {"data": [{"index": 0, "embedding": [...]}, ...], "usage": {"prompt_tokens": 123}}
"""

from __future__ import annotations

import http.client
import json
import logging
import random
import time
import urllib.error
import urllib.request

logger = logging.getLogger("MC_RAG")

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class EmbeddingError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class EmbeddingClient:
    """批量把文本转成向量。所有方法都是同步的，失败会重试。"""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        model: str = "",
        batch_size: int = 16,
        timeout: int = 120,
        retries: int = 4,
        delay: float = 0.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        if not self.base_url.endswith("/embeddings"):
            self.base_url = self.base_url + "/embeddings"
        self.api_key = api_key
        self.model = model
        self.batch_size = max(1, batch_size)
        self.timeout = timeout
        self.retries = retries
        self.delay = delay
        self.dim: int | None = None
        self.total_tokens = 0
        self.total_requests = 0

    # ------------------------------------------------------------------ 内部
    def _post(self, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(self.base_url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            body = response.read().decode("utf-8", "replace")
        return json.loads(body)

    def _request(self, texts: list[str]) -> dict:
        payload = {"model": self.model, "input": texts, "encoding_format": "float"}
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                result = self._post(payload)
                self.total_requests += 1
                usage = result.get("usage") or {}
                self.total_tokens += int(usage.get("prompt_tokens") or usage.get("total_tokens") or 0)
                if self.delay:
                    time.sleep(self.delay)
                return result
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:400]
                if exc.code not in RETRY_STATUS or attempt >= self.retries:
                    raise EmbeddingError(
                        f"Embeddings 接口返回 HTTP {exc.code}：{body}", exc.code, body
                    ) from exc
                wait = min(2**attempt + random.uniform(0, 0.5), 30.0)
                logger.warning("Embeddings HTTP %s，%.1fs 后重试（%d/%d）", exc.code, wait, attempt + 1, self.retries)
                time.sleep(wait)
                last_error = exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, http.client.HTTPException) as exc:
                if attempt >= self.retries:
                    raise EmbeddingError(f"Embeddings 请求失败：{exc}") from exc
                wait = min(2**attempt + random.uniform(0, 0.5), 30.0)
                logger.warning("Embeddings 请求异常（%s），%.1fs 后重试（%d/%d）", exc, wait, attempt + 1, self.retries)
                time.sleep(wait)
                last_error = exc
        raise EmbeddingError(f"Embeddings 重试耗尽：{last_error}")

    # ------------------------------------------------------------------ 公开
    def embed(self, texts: list[str]) -> list[list[float]]:
        """把一批文本转成向量，顺序与输入一致。"""
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            result = self._request(batch)
            items = sorted(result.get("data", []), key=lambda item: item.get("index", 0))
            if len(items) != len(batch):
                raise EmbeddingError(f"返回条数不符：期望 {len(batch)}，实际 {len(items)}")
            for item in items:
                vector = item.get("embedding") or []
                if not vector:
                    raise EmbeddingError("接口返回了空向量")
                if self.dim is None:
                    self.dim = len(vector)
                elif len(vector) != self.dim:
                    raise EmbeddingError(f"向量维度不一致：{len(vector)} != {self.dim}")
                vectors.append(vector)
        return vectors

    def probe(self) -> int:
        """探一次接口，返回向量维度（也顺便验证 key / model 是否正确）。"""
        vectors = self.embed(["Minecraft 红石电路"])
        return len(vectors[0])
