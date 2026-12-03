"""FTS5（trigram）词法检索：不需要 key、不需要向量库，纯标准库。

查询策略：
- 查询串切成三字窗口（trigram），去重后拼成 ``"红石中" OR "石中继" OR "中继器"``；
- 排序用 FTS5 内置 BM25，列权重 ``title > heading_text > text``；
- 少于 3 个字的查询（如"红石"）没有 trigram，退回 ``LIKE '%红石%'``
  （trigram 索引能加速 LIKE，不会全表扫）。
"""

from __future__ import annotations

import os
import re
import sqlite3

from base.config import config

# trigram 分词把标点也算进去了，查询侧统一只保留汉字/字母/数字
_CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def trigrams(text: str, size: int = 3) -> list[str]:
    cleaned = _CLEAN_RE.sub("", text.lower())
    seen: dict[str, None] = {}
    for i in range(len(cleaned) - size + 1):
        seen.setdefault(cleaned[i : i + size], None)
    return list(seen)


def build_match(query: str, size: int = 3) -> str | None:
    grams = trigrams(query, size)
    if not grams:
        return None
    return " OR ".join('"' + gram.replace('"', '""') + '"' for gram in grams)


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or os.path.join(config.DATA_DIR, "fts.sqlite3")
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到索引 {path}，先跑 python scripts/build_fts.py")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA temp_store=MEMORY")  # 沙箱里 TEMP 不可写，排序会报 unable to open database
    return conn


# 标题索引：20303 篇文档的 (doc_id, title_lower, doc_type, first_chunk_index) 常驻内存，
# 只在库文件变更后重建。原来用 instr(lower(?), lower(title)) 全表扫 75935 行，
# 实测占掉整条词法检索 240 多毫秒；换成内存子串匹配后 <1 毫秒。
_TITLE_CACHE: dict[str, tuple[float, list[tuple[str, str, str, int]]]] = {}


def _title_index(conn: sqlite3.Connection, db_path: str) -> list[tuple[str, str, str, int]]:
    try:
        mtime = os.path.getmtime(db_path)
    except OSError:
        mtime = 0.0
    cached = _TITLE_CACHE.get(db_path)
    if cached and cached[0] == mtime:
        return cached[1]
    rows = conn.execute(
        "SELECT doc_id, title, doc_type, MIN(chunk_index) AS first_index"
        " FROM chunks GROUP BY doc_id"
    ).fetchall()
    index = [
        (row["doc_id"], (row["title"] or "").lower(), row["doc_type"] or "", row["first_index"] or 0)
        for row in rows
    ]
    _TITLE_CACHE[db_path] = (mtime, index)
    return index


def search(
    query: str,
    limit: int = 10,
    doc_type: str | None = None,
    db_path: str | None = None,
    snippet_chars: int = 120,
    title_boost: bool = True,
) -> list[dict]:
    conn = connect(db_path)
    try:
        results: list[dict] = []
        if title_boost:
            results.extend(_title_hits(conn, query, limit, doc_type, snippet_chars, db_path))
        results.extend(_fts_hits(conn, query, limit, doc_type, snippet_chars))
    finally:
        conn.close()

    # 按 chunk_id 去重，标题命中的排在前面
    merged: dict[str, dict] = {}
    for hit in results:
        merged.setdefault(hit["chunk_id"], hit)
    return list(merged.values())[:limit]


def _title_hits(
    conn: sqlite3.Connection,
    query: str,
    limit: int,
    doc_type: str | None,
    snippet_chars: int,
    db_path: str | None = None,
) -> list[dict]:
    """标题是查询串子串的文档优先返回（"刷怪笼怎么用" → mcwiki:刷怪笼）。

    用的是内存里的标题表（见 ``_title_index``），不再对 chunks 全表做 ``instr``。
    """
    needle = query.strip().lower()
    if not needle:
        return []
    index = _title_index(conn, db_path or os.path.join(config.DATA_DIR, "fts.sqlite3"))
    # 注意方向：标题是查询串的**子串**（"刷怪笼" ⊂ "刷怪笼怎么用"），不是反过来。
    matched = [
        (doc_id, title, first_index)
        for doc_id, title, dtype, first_index in index
        if title and title in needle and (not doc_type or dtype == doc_type)
    ]
    if not matched:
        return []
    # 标题越长越具体（"刷怪笼机制" 优于 "刷怪笼"），与原 instr 实现的排序保持一致
    matched.sort(key=lambda item: len(item[1]), reverse=True)
    matched = matched[:3]

    hits: list[dict] = []
    for doc_id, _title, _first in matched:
        rows = conn.execute(
            "SELECT chunk_id, doc_id, doc_type, title, heading_text, url, char_count, text"
            " FROM chunks WHERE doc_id = ? ORDER BY chunk_index LIMIT 2",
            (doc_id,),
        ).fetchall()
        for row in rows:
            text = row["text"] or ""
            hits.append(
                {
                    "chunk_id": row["chunk_id"],
                    "doc_id": row["doc_id"],
                    "doc_type": row["doc_type"],
                    "title": row["title"],
                    "heading_text": row["heading_text"],
                    "url": row["url"],
                    "char_count": row["char_count"],
                    "score": -1000.0,
                    "snippet": text[:snippet_chars].replace("\n", " "),
                }
            )
    return hits[: max(limit, 1)]


def _fts_hits(
    conn: sqlite3.Connection,
    query: str,
    limit: int,
    doc_type: str | None,
    snippet_chars: int,
) -> list[dict]:
    match = build_match(query)
    columns = "c.chunk_id, c.doc_id, c.doc_type, c.title, c.heading_text, c.url, c.char_count, c.text"
    if match:
        sql = (
            f"SELECT {columns}, bm25(chunks_fts, 3.0, 2.0, 1.0) AS score"
            " FROM chunks_fts JOIN chunks c ON c.rowid = chunks_fts.rowid"
            " WHERE chunks_fts MATCH ?"
        )
        params: list = [match]
        if doc_type:
            sql += " AND c.doc_type = ?"
            params.append(doc_type)
        sql += " ORDER BY score LIMIT ?"
        params.append(limit)
    else:
        sql = f"SELECT {columns}, 0.0 AS score FROM chunks c WHERE c.text LIKE ?"
        params = [f"%{query.strip()}%"]
        if doc_type:
            sql += " AND c.doc_type = ?"
            params.append(doc_type)
        sql += " LIMIT ?"
        params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    results: list[dict] = []
    for row in rows:
        text = row["text"] or ""
        results.append(
            {
                "chunk_id": row["chunk_id"],
                "doc_id": row["doc_id"],
                "doc_type": row["doc_type"],
                "title": row["title"],
                "heading_text": row["heading_text"],
                "url": row["url"],
                "char_count": row["char_count"],
                "score": float(row["score"]),
                "snippet": text[:snippet_chars].replace("\n", " "),
            }
        )
    return results
