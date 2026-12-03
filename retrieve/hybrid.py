"""混合检索：向量一路 + 词法一路，用 RRF 融合。

为什么不用分数相加：余弦相似度和 bm25 不同量纲，归一化也很脆；RRF 只看排名
（``score = Σ w / (k + rank)``），不需要调尺度，工程上最稳。

    词法：sqlite FTS5 trigram，擅长专有名词（"红石中继器"、"GTNH"）
    向量：text-embedding-v4，擅长改写问法（"怎么让刷怪笼一直刷怪"）

两路各取 top-N 融合，通常比单路稳；具体能涨多少要跑 ``eval_retrieval.py`` 才知道。
"""

from __future__ import annotations

import re

from retrieve import fts

DEFAULT_K = 60

# 英文/数字单词（含连字符），用来做"标题覆盖全部关键词"的判定
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9'\-]{2,}")
# 连续中文片段，用来做"小节标题命中问题关键词"的判定
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _latin_tokens(query: str, min_len: int = 3) -> list[str]:
    """抽出长度足够的拉丁词，过滤掉问句里的常见虚词。

    阈值取 3 而不是 4：``BSL``、``GT``、``AE2`` 这类三个字符的专名很常见，
    用 4 会把 "BSL 光影怎么调亮度" 里的关键品牌名整条丢掉。
    """
    stop = {"what", "which", "where", "how", "does", "need", "with", "this", "that", "the", "and", "for", "shader", "mod", "any"}
    return [word for word in _WORD_RE.findall(query.lower()) if len(word) >= min_len and word not in stop]


def _heading_hits_query(heading: str, query: str) -> bool:
    """小节标题里有没有 2 字以上的片段出现在问题里（"用途 > 延迟信号" vs "…怎么调延迟"）。

    同一篇文档常常有十几块，融合分只看名次时容易把对的块挤掉（比如问到"调延迟"却
    捞出"生成/强化信号"两块）。小节标题往往就是答案所在，用它的 bigram 命中做加分最便宜。
    """
    if not heading or not query:
        return False
    for run in _CJK_RUN_RE.findall(heading):
        for start in range(len(run) - 1):
            if run[start : start + 2] in query:
                return True
    return False


def fuse(
    hit_lists: list[list[dict]],
    weights: list[float] | None = None,
    k: int = DEFAULT_K,
    top: int = 10,
    dedupe: str = "chunk",
    query: str = "",
    title_bonus: float = 0.02,
) -> list[dict]:
    """RRF 融合多路结果，返回按融合分排序的命中列表。

    ``dedupe="chunk"`` 按 chunk_id 去重；``"doc"`` 按 doc_id 去重（同一篇只留排名最靠前的一块）。

    ``title_bonus``：标题和问题对得上的再加一点分。RRF 只看名次，容易出现
    "标题精确命中的正主"输给"两路都沾边的衍生页"（如 ``红石中继器`` vs ``红石中继器/DV``），
    标题完全等于问题、或问题以标题开头时给个固定加分最省事。
    """
    weights = weights or [1.0] * len(hit_lists)
    merged: dict[str, dict] = {}
    key_field = "doc_id" if dedupe == "doc" else "chunk_id"

    for hits, weight in zip(hit_lists, weights):
        for rank, hit in enumerate(hits, start=1):
            key = hit.get(key_field) or hit.get("chunk_id", "")
            contribution = weight / (k + rank)
            if key in merged:
                merged[key]["score"] += contribution
                merged[key].setdefault("sources", set()).add(hit.get("_source", ""))
            else:
                record = dict(hit)
                record["score"] = contribution
                record["sources"] = {hit.get("_source", "")}
                merged[key] = record

    if query and title_bonus > 0:
        needle = query.strip().lower()
        # 中文问句里混英文专名（"Complementary Reimagined 光影要什么配置"）时，
        # "标题包含全部英文关键词"比整串子串匹配更管用
        tokens = _latin_tokens(query)
        for item in merged.values():
            title = (item.get("title") or "").strip().lower()
            if not title:
                continue
            if title == needle:
                item["score"] += title_bonus * 2
                item["title_match"] = "exact"
            elif needle.startswith(title):
                item["score"] += title_bonus
                item["title_match"] = "prefix"
            elif title.startswith(needle):
                item["score"] += title_bonus
                item["title_match"] = "prefix"
            elif title in needle or needle in title:
                item["score"] += title_bonus / 2
                item["title_match"] = "partial"
            elif tokens and all(token in title for token in tokens):
                item["score"] += title_bonus
                item["title_match"] = "tokens"
            if _heading_hits_query(item.get("heading_text") or "", needle):
                item["score"] += title_bonus
                item["heading_match"] = True

    ordered = sorted(merged.values(), key=lambda item: item["score"], reverse=True)[:top]
    for item in ordered:
        item["sources"] = sorted(s for s in item["sources"] if s)
        item["score"] = round(item["score"], 5)
    return ordered


def search(
    query: str,
    *,
    vector_hits: list[dict],
    fts_hits: list[dict] | None = None,
    weight_vector: float = 1.0,
    weight_fts: float = 1.0,
    top: int = 10,
    dedupe: str = "chunk",
    k: int = DEFAULT_K,
    title_bonus: float = 0.02,
) -> list[dict]:
    """把已经算好的两路命中融合起来（调用方负责各自取 top-N）。"""
    for hit in vector_hits:
        hit.setdefault("_source", "vector")
    lists = [vector_hits]
    weights = [weight_vector]
    if fts_hits is not None:
        for hit in fts_hits:
            hit.setdefault("_source", "fts")
        lists.append(fts_hits)
        weights.append(weight_fts)
    return fuse(lists, weights=weights, k=k, top=top, dedupe=dedupe, query=query, title_bonus=title_bonus)


def search_fts_only(query: str, top: int = 10, doc_type: str | None = None, db_path: str | None = None) -> list[dict]:
    return fts.search(query, limit=top, doc_type=doc_type, db_path=db_path)
