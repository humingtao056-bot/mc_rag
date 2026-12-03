"""Qdrant 的极简 REST 客户端（纯标准库 urllib）。

不依赖 ``qdrant-client``：Qdrant 的 HTTP API 足够简单，直接用 urllib 调即可，
这样本机（装不了第三方包）也能建库、灌数据、检索。

约定：point id 用**行号**（从 0 开始，稳定且递增），真正的 ``chunk_id`` 放 payload，
检索结果里再取出来。这样重复导入时 id 不会冲突，也便于"重灌一段"。
"""

from __future__ import annotations

import json
import logging
import random
import time
import urllib.error
import urllib.request

logger = logging.getLogger("MC_RAG")

RETRY_STATUS = {429, 500, 502, 503, 504}

DISTANCE = "Cosine"


class QdrantError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class QdrantStore:
    def __init__(self, url: str = "http://127.0.0.1:6333", api_key: str = "", timeout: int = 120) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    # ------------------------------------------------------------------ HTTP
    def _request(self, method: str, path: str, payload: dict | None = None, retries: int = 3) -> dict:
        url = f"{self.url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["api-key"] = self.api_key
        last: Exception | None = None
        for attempt in range(retries + 1):
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = response.read().decode("utf-8", "replace")
                return json.loads(body) if body else {}
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:500]
                if exc.code not in RETRY_STATUS or attempt >= retries:
                    raise QdrantError(f"Qdrant HTTP {exc.code}：{body}", exc.code, body) from exc
                wait = min(2**attempt + random.uniform(0, 0.5), 20.0)
                logger.warning("Qdrant HTTP %s，%.1fs 后重试", exc.code, wait)
                time.sleep(wait)
                last = exc
            except urllib.error.URLError as exc:
                if attempt >= retries:
                    raise QdrantError(f"Qdrant 连接失败：{exc}（确认容器已启动、端口 6333 可达）") from exc
                wait = min(2**attempt + random.uniform(0, 0.5), 20.0)
                logger.warning("Qdrant 连接异常（%s），%.1fs 后重试", exc, wait)
                time.sleep(wait)
                last = exc
        raise QdrantError(f"Qdrant 重试耗尽：{last}")

    # ------------------------------------------------------------------ 集合
    def collection_info(self, name: str) -> dict | None:
        try:
            result = self._request("GET", f"/collections/{name}")
        except QdrantError as exc:
            if exc.status == 404:
                return None
            raise
        return result.get("result")

    def exists(self, name: str) -> bool:
        return self.collection_info(name) is not None

    def delete_collection(self, name: str) -> None:
        try:
            self._request("DELETE", f"/collections/{name}")
        except QdrantError as exc:
            if exc.status != 404:
                raise

    def create_collection(
        self,
        name: str,
        dim: int,
        distance: str = DISTANCE,
        quantize: bool = True,
        on_disk_payload: bool = True,
    ) -> None:
        vectors: dict = {"size": dim, "distance": distance}
        if quantize:
            vectors["quantization_config"] = {
                "scalar": {"type": "int8", "quantile": 0.99, "always_ram": True}
            }
        payload = {
            "vectors": vectors,
            "on_disk_payload": on_disk_payload,
            "optimizers_config": {"default_segment_number": 2},
        }
        self._request("PUT", f"/collections/{name}", payload)

    def create_payload_indexes(self, name: str) -> None:
        """给常用的过滤字段建索引（doc_type / doc_id / lang）。"""
        for field, schema in (
            ("doc_type", "keyword"),
            ("doc_id", "keyword"),
            ("lang", "keyword"),
        ):
            try:
                self._request(
                    "PUT",
                    f"/collections/{name}/index?wait=true",
                    {"field_name": field, "field_schema": schema},
                )
            except QdrantError as exc:  # 已存在时 Qdrant 会返回 400
                logger.debug("建索引 %s 跳过：%s", field, exc)

    # ------------------------------------------------------------------ 数据
    def upsert(self, name: str, points: list[dict], wait: bool = False) -> dict:
        return self._request(
            "PUT", f"/collections/{name}/points?wait={'true' if wait else 'false'}", {"points": points}
        )

    def count(self, name: str) -> int:
        result = self._request("POST", f"/collections/{name}/points/count", {"exact": True})
        return int((result.get("result") or {}).get("count", 0))

    def search(
        self,
        name: str,
        vector: list[float],
        limit: int = 10,
        doc_type: str | None = None,
        with_payload: bool = True,
        score_threshold: float | None = None,
    ) -> list[dict]:
        payload: dict = {
            "vector": vector,
            "limit": limit,
            "with_payload": with_payload,
            "with_vector": False,
        }
        if doc_type:
            payload["filter"] = {"must": [{"key": "doc_type", "match": {"value": doc_type}}]}
        if score_threshold is not None:
            payload["score_threshold"] = score_threshold
        result = self._request("POST", f"/collections/{name}/points/search", payload)
        return result.get("result", []) or []

    def snapshot(self, name: str) -> dict:
        return self._request("POST", f"/collections/{name}/snapshots")
