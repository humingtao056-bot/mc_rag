"""bge-m3 稀疏向量检索（倒排表打分）。

和 FTS5 trigram 的区别：trigram 是按三个字滑窗匹配，中文里"红石中继器"和"红石比较器"
会共享一堆片段；bge-m3 的稀疏权重是按模型 token 学的，同一个 token 的权重直接反映
这个词对这段文本的重要程度，打分更接近"词的重要度"而不是"字面重合度"。

数据侧由 `scripts/embed_sparse.py` 生成（`data/sparse.sqlite3` 里的 postings 倒排表），
查询侧把问题送 `/sparse` 拿权重，然后在这个倒排表上做点积。
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.request

DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "sparse.sqlite3")
DEFAULT_URL = os.environ.get("MC_RAG_SPARSE_URL", "http://127.0.0.1:8100/sparse")


class SparseError(RuntimeError):
    pass


class SparseClient:
    """从本地 embed 服务拿稀疏权重（bge-m3 稀疏头在那边已经加载好了）。"""

    def __init__(self, base_url: str = DEFAULT_URL, timeout: float = 15.0) -> None:
        self.base_url = base_url
        self.timeout = timeout

    def encode(self, text: str) -> dict[int, float]:
        body = json.dumps({"input": [text], "min_weight": 0.001, "max_tokens": 128},
                          ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url, data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 拿不到就走词法兜底
            raise SparseError(f"稀疏编码失败：{exc}") from exc
        rows = data.get("data") or []
        if not rows:
            return {}
        return {int(k): float(v) for k, v in (rows[0].get("weights") or {}).items()}

    def available(self) -> bool:
        try:
            self.encode("红石中继器")
            return True
        except SparseError:
            return False


class SparseIndex:
    """postings 倒排表上的点积检索（纯 sqlite，标准库）。"""

    def __init__(self, db_path: str = DEFAULT_DB) -> None:
        self.db_path = db_path
        if not os.path.exists(db_path):
            raise SparseError(f"没有稀疏索引：{db_path}（先跑 scripts/embed_sparse.py）")

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        # 沙箱里 TEMP 目录不可写，任何需要临时文件的排序/聚合都会报
        # "unable to open database file"，所以强制走内存临时表
        conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    def search(self, weights: dict[int, float], limit: int = 30,
               fts_db: str = "", min_score: float = 0.0) -> list[dict]:
        """返回块级命中（按点积分排序），带上 fts 库里的标题/类型等元数据。"""
        if not weights:
            return []
        token_ids = list(weights)[:128]
        marks = ",".join("?" * len(token_ids))
        scores: dict[str, float] = {}
        conn = self.connect()
        try:
            rows = conn.execute(
                f"SELECT chunk_id, token_id, weight FROM postings WHERE token_id IN ({marks})",
                token_ids,
            )
            for chunk_id, token_id, weight in rows:
                scores[chunk_id] = scores.get(chunk_id, 0.0) + weight * weights.get(int(token_id), 0.0)
        finally:
            conn.close()
        if not scores:
            return []
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        ranked = [(cid, score) for cid, score in ranked if score >= min_score][:limit]

        meta = _chunk_meta([cid for cid, _ in ranked], fts_db) if fts_db else {}
        hits: list[dict] = []
        for chunk_id, score in ranked:
            info = meta.get(chunk_id, {})
            hits.append({
                "chunk_id": chunk_id,
                "doc_id": info.get("doc_id", ""),
                "doc_type": info.get("doc_type", ""),
                "title": info.get("title", ""),
                "heading_text": info.get("heading_text", ""),
                "url": info.get("url", ""),
                "score": round(score, 5),
                "_source": "sparse",
            })
        return [hit for hit in hits if hit["doc_id"]]


def _chunk_meta(chunk_ids: list[str], fts_db: str) -> dict[str, dict]:
    """从 fts 库（chunks 表）取元数据；拿不到就留空，融合时按 chunk_id 对齐。"""
    if not chunk_ids:
        return {}
    out: dict[str, dict] = {}
    try:
        conn = sqlite3.connect(f"file:{fts_db}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        for start in range(0, len(chunk_ids), 200):
            batch = chunk_ids[start:start + 200]
            marks = ",".join("?" * len(batch))
            for row in conn.execute(
                f"SELECT chunk_id, doc_id, doc_type, title, heading_text, url FROM chunks WHERE chunk_id IN ({marks})",
                batch,
            ):
                out[row[0]] = {
                    "doc_id": row[1] or "",
                    "doc_type": row[2] or "",
                    "title": row[3] or "",
                    "heading_text": row[4] or "",
                    "url": row[5] or "",
                }
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    return out


__all__ = ["SparseClient", "SparseIndex", "SparseError", "DEFAULT_DB", "DEFAULT_URL"]
