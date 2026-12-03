"""FQA（常见问答库）检索层：问题向量近似命中就直接给答案，不走进检索+生成。

设计取舍：
- 只在**近似重复问法**（默认相似度 ≥ 0.92）时才直接答，宁可少命中也不要答错题。
  实测 64 条评测问题里，0.85 以上基本只剩"同义改写"（"潮涌核心怎么激活" ≈
  "潮涌核心怎么才能激活？"），0.80 附近就开始出现"问的是另一个东西"。
- 没命中就把控制权交回 RAG（`None`），调用方不需要感知。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from store.milvus import MilvusError, MilvusStore

DEFAULT_COLLECTION = os.environ.get("MC_RAG_FQA_COLLECTION", "mc_fqa")
DEFAULT_THRESHOLD = float(os.environ.get("MC_RAG_FQA_THRESHOLD", "0.92"))

OUTPUT_FIELDS = ["fqa_id", "question", "answer", "doc_id", "chunk_id", "doc_type", "title", "url"]


@dataclass
class FqaHit:
    question: str
    answer: str
    score: float
    fqa_id: str
    doc_id: str
    chunk_id: str
    doc_type: str
    title: str
    url: str

    def to_source(self) -> dict:
        """字段对齐 ask.build_context 的 sources（打印引用时按同一套 key 取）。"""
        return {
            "index": 1,
            "doc_id": self.doc_id,
            "title": self.title or self.doc_id,
            "heading_text": "",
            "doc_type": self.doc_type,
            "url": self.url,
            "chars": len(self.answer),
        }


class FqaError(RuntimeError):
    pass


class FqaIndex:
    def __init__(self, store: MilvusStore, collection: str = DEFAULT_COLLECTION,
                 threshold: float = DEFAULT_THRESHOLD):
        self.store = store
        self.collection = collection
        self.threshold = threshold

    def available(self) -> bool:
        try:
            return self.store.has_collection(self.collection)
        except (MilvusError, OSError, ValueError):
            return False

    def search(self, vector: list[float], threshold: float | None = None) -> FqaHit | None:
        """返回相似度最高且过阈值的一条；否则 None。"""
        cutoff = self.threshold if threshold is None else threshold
        try:
            hits = self.store.search(self.collection, vector, limit=1, output_fields=OUTPUT_FIELDS)
        except MilvusError:
            return None
        if not hits:
            return None
        top = hits[0]
        score = float(top.get("distance") or 0.0)
        if score < cutoff:
            return None
        return FqaHit(
            question=str(top.get("question") or ""),
            answer=str(top.get("answer") or ""),
            score=score,
            fqa_id=str(top.get("fqa_id") or ""),
            doc_id=str(top.get("doc_id") or ""),
            chunk_id=str(top.get("chunk_id") or ""),
            doc_type=str(top.get("doc_type") or ""),
            title=str(top.get("title") or ""),
            url=str(top.get("url") or ""),
        )
