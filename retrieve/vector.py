"""本地向量检索：直接扫 ``vectors.f32``，不依赖任何向量库。

7.5 万块 × 1024 维在纯 Python 下能不能用？能——把点积交给
``sum(map(mul, row, query))``（循环在 C 层），一次全量扫描约 3–5 秒，
够做离线评测和"没起 Milvus 时先看看效果"。

线上还是走 Milvus，这个模块只负责两件事：评测基线、以及没有服务时的兜底。
"""

from __future__ import annotations

import array
import json
import math
import os
from operator import mul

DEFAULT_VECTORS = os.path.join("data", "vectors", "vectors.f32")
DEFAULT_IDS = os.path.join("data", "vectors", "ids.jsonl")
DEFAULT_STATE = os.path.join("data", "vectors", "embed_state.json")


class VectorIndex:
    """行主序 float32 向量文件的内存索引。"""

    def __init__(self, vectors_path: str = DEFAULT_VECTORS, ids_path: str = DEFAULT_IDS, state_path: str = DEFAULT_STATE):
        with open(state_path, encoding="utf-8") as fh:
            state = json.load(fh)
        self.dim = int(state["dim"])
        self.rows = int(state["rows"])
        self.model = state.get("model", "")

        self.vectors = array.array("f")
        with open(vectors_path, "rb") as fh:
            self.vectors.frombytes(fh.read(self.rows * self.dim * 4))
        actual = len(self.vectors) // self.dim if self.dim else 0
        if actual < self.rows:
            raise ValueError(f"向量文件不完整：state 记 {self.rows} 行，文件里只有 {actual} 行")
        self.rows = actual

        with open(ids_path, encoding="utf-8") as fh:
            self.ids = [json.loads(line) for line in fh][: self.rows]
        if len(self.ids) < self.rows:
            raise ValueError(f"ids.jsonl 只有 {len(self.ids)} 行，少于向量行数 {self.rows}")

        self.norms = []
        for row in range(self.rows):
            offset = row * self.dim
            chunk = self.vectors[offset : offset + self.dim]
            self.norms.append(math.sqrt(sum(map(mul, chunk, chunk))) or 1.0)

    def _normalized(self, vector: list[float]) -> tuple[list[float], float]:
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return vector, norm

    def search(
        self,
        vector: list[float],
        top: int = 10,
        doc_type: str | None = None,
        dedupe_docs: bool = False,
    ) -> list[dict]:
        """返回 ``[{row, score, chunk_id, doc_id, ...}]``，score 是余弦相似度。"""
        query, query_norm = self._normalized(vector)
        dim = self.dim
        scored: list[tuple[float, int]] = []
        for row in range(self.rows):
            if doc_type and self.ids[row].get("doc_type") != doc_type:
                continue
            offset = row * dim
            chunk = self.vectors[offset : offset + dim]
            score = sum(map(mul, chunk, query)) / (self.norms[row] * query_norm)
            scored.append((score, row))
        scored.sort(reverse=True)

        hits: list[dict] = []
        seen: set[str] = set()
        for score, row in scored:
            record = dict(self.ids[row])
            if dedupe_docs:
                doc_id = record.get("doc_id", "")
                if doc_id in seen:
                    continue
                seen.add(doc_id)
            record["score"] = round(score, 4)
            record["row"] = row
            hits.append(record)
            if len(hits) >= top:
                break
        return hits


def load_texts(chunks_path: str = os.path.join("data", "chunks.jsonl")) -> dict[str, str]:
    """chunk_id → 正文，用于把检索结果还原成可读文本（116 MB，只按需加载）。"""
    texts: dict[str, str] = {}
    with open(chunks_path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            record = json.loads(line)
            texts[record["chunk_id"]] = record.get("text", "")
    return texts
