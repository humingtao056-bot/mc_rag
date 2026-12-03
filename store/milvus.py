"""Milvus 2.5 的 REST 客户端（纯 urllib，无 pymilvus）。

本项目装不了第三方包，但 Milvus 从 2.4 起自带 RESTful API（默认与 gRPC 共用
19530 端口，路径前缀 ``/v2/vectordb``），下面这套方法与 pymilvus 的常用调用
一一对应：建集合 / 建索引 / 插入 / 建载入 / 检索 / 计数 / 删除。

    from store.milvus import MilvusStore
    db = MilvusStore("http://127.0.0.1:19530", db_name="mc_rag")
    db.load_or_create("mc_chunks", dim=1024)
    db.insert("mc_chunks", rows)
    hits = db.search("mc_chunks", vector, limit=5, expr='doc_type == "wiki"')
"""

from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request

RETRY_STATUS = {429, 500, 502, 503, 504}


class MilvusError(RuntimeError):
    def __init__(self, message: str, code: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.body = body


class MilvusStore:
    def __init__(
        self,
        uri: str = "http://127.0.0.1:19530",
        db_name: str = "default",
        token: str = "",
        timeout: int = 120,
        retries: int = 3,
    ) -> None:
        self.uri = uri.rstrip("/")
        self.db_name = db_name
        self.token = token
        self.timeout = timeout
        self.retries = retries

    # ------------------------------------------------------------------ HTTP
    def _post(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(self.uri + path, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace"))

    def _call(self, path: str, payload: dict | None = None) -> dict:
        payload = dict(payload or {})
        if self.db_name and self.db_name != "default":
            payload.setdefault("dbName", self.db_name)
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                result = self._post(path, payload)
            except urllib.error.HTTPError as exc:
                text = exc.read().decode("utf-8", "replace")[:400]
                if exc.code not in RETRY_STATUS or attempt >= self.retries:
                    raise MilvusError(f"Milvus HTTP {exc.code}：{text}", exc.code, text) from exc
                time.sleep(min(2**attempt + random.uniform(0, 0.5), 30.0))
                last = exc
                continue
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt >= self.retries:
                    raise MilvusError(f"Milvus 请求失败：{exc}") from exc
                time.sleep(min(2**attempt + random.uniform(0, 0.5), 30.0))
                last = exc
                continue

            code = result.get("code", 0)
            if code not in (0, 200):
                raise MilvusError(
                    f"Milvus 返回错误 {code}：{result.get('message', '')}", code, json.dumps(result, ensure_ascii=False)[:400]
                )
            return result.get("data") or {}
        raise MilvusError(f"Milvus 重试耗尽：{last}")

    # ------------------------------------------------------------- collections
    def has_collection(self, name: str) -> bool:
        data = self._call("/v2/vectordb/collections/has", {"collectionName": name})
        return bool(data.get("has"))

    def list_collections(self) -> list[str]:
        data = self._call("/v2/vectordb/collections/list", {})
        return list(data.get("collectionNames") or data.get("collections") or [])

    def describe(self, name: str) -> dict:
        data = self._call("/v2/vectordb/collections/describe", {"collectionName": name})
        return data

    def drop_collection(self, name: str) -> None:
        self._call("/v2/vectordb/collections/drop", {"collectionName": name})

    def create_collection(self, name: str, dim: int, metric: str = "IP", index_type: str = "AUTOINDEX",
                          extra_fields: list[dict] | None = None) -> None:
        """建集合：id 主键 + 元数据字段 + 稠密向量。

        `extra_fields` 给别的用途（如 FQA 问答库）覆盖默认的元数据字段，
        默认那套是给 chunk 表用的。
        """
        meta_fields = extra_fields if extra_fields is not None else [
            {"fieldName": "chunk_id", "dataType": "VarChar", "elementTypeParams": {"max_length": "191"}},
            {"fieldName": "doc_id", "dataType": "VarChar", "elementTypeParams": {"max_length": "191"}},
            {"fieldName": "doc_type", "dataType": "VarChar", "elementTypeParams": {"max_length": "32"}},
            {"fieldName": "title", "dataType": "VarChar", "elementTypeParams": {"max_length": "1024"}},
            {"fieldName": "heading_text", "dataType": "VarChar", "elementTypeParams": {"max_length": "4096"}},
            {"fieldName": "url", "dataType": "VarChar", "elementTypeParams": {"max_length": "2048"}},
            {"fieldName": "char_count", "dataType": "Int64"},
        ]
        schema = {
            "autoId": False,
            "enableDynamicField": False,
            "fields": [
                {"fieldName": "id", "dataType": "VarChar", "isPrimary": True,
                 "elementTypeParams": {"max_length": "64"}},
                {"fieldName": "dense_vector", "dataType": "FloatVector",
                 "elementTypeParams": {"dim": dim}},
                *meta_fields,
            ],
        }
        payload = {
            "collectionName": name,
            "schema": schema,
            "indexParams": [
                {
                    "indexName": "dense_index",
                    "fieldName": "dense_vector",
                    "metricType": metric,
                    "indexType": index_type,
                    "params": {},
                }
            ],
        }
        self._call("/v2/vectordb/collections/create", payload)

    def load_collection(self, name: str) -> None:
        self._call("/v2/vectordb/collections/load", {"collectionName": name})

    def load_or_create(self, name: str, dim: int, metric: str = "IP") -> bool:
        """集合不存在就建；返回是否新建。"""
        if self.has_collection(name):
            self.load_collection(name)
            return False
        self.create_collection(name, dim, metric)
        self.load_collection(name)
        return True

    # ------------------------------------------------------------------ data
    def insert(self, name: str, rows: list[dict]) -> int:
        if not rows:
            return 0
        data = self._call("/v2/vectordb/entities/insert", {"collectionName": name, "data": rows})
        return int(data.get("insertCount") or len(rows))

    def flush(self, name: str) -> None:
        try:
            self._call("/v2/vectordb/collections/flush", {"collectionName": name})
        except MilvusError:
            pass  # 有的版本没有这个接口，插入后自动可见

    def delete_by_expr(self, name: str, expr: str) -> None:
        self._call("/v2/vectordb/entities/delete", {"collectionName": name, "filter": expr})

    def count(self, name: str) -> int:
        """实体数。优先用 get_stats（不需要 filter）；老版本退回带 filter 的 query。"""
        try:
            data = self._call(
                "/v2/vectordb/collections/get_stats",
                {"collectionName": name, "dbName": self.db_name},
            )
            if isinstance(data, dict) and "rowCount" in data:
                return int(data["rowCount"])
        except MilvusError:
            pass
        data = self._call(
            "/v2/vectordb/entities/query",
            {"collectionName": name, "filter": 'id != ""', "outputFields": ["count(*)"]},
        )
        rows = data if isinstance(data, list) else data.get("data") or []
        if rows and isinstance(rows[0], dict):
            return int(rows[0].get("count(*)", 0))
        return 0

    # ---------------------------------------------------------------- search
    def search(
        self,
        name: str,
        vector: list[float],
        limit: int = 5,
        expr: str = "",
        output_fields: list[str] | None = None,
        metric: str = "IP",
    ) -> list[dict]:
        payload = {
            "collectionName": name,
            "data": [vector],
            "annsField": "dense_vector",
            "limit": limit,
            "outputFields": output_fields
            or ["chunk_id", "doc_id", "doc_type", "title", "heading_text", "url", "char_count"],
            "searchParams": {"metricType": metric, "params": {}},
        }
        if expr:
            payload["filter"] = expr
        data = self._call("/v2/vectordb/entities/search", payload)
        hits = data if isinstance(data, list) else data.get("data") or []
        # REST 返回 [[{...}]]，取第一条查询的结果
        if hits and isinstance(hits[0], list):
            hits = hits[0]
        return hits or []
