"""检索主链路：Milvus 稠密 + sqlite FTS 词法 → RRF 融合 → （可选）重排 → 文档级去重。

``scripts/ask.py`` 和 ``scripts/eval_retrieval.py`` 都走这里，避免两条实现慢慢跑偏：

    召回用 top-N 换召回率（候选池 30~50 块都行，反正便宜）
    重排用 cross-encoder 把真正回答问题的块顶上来（只读前 P 块，控制成本）
    最后按文档去重，保证一篇文档别占满上下文

重排是可选的：不传 ``reranker`` 就是原来的 RRF 结果。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from retrieve import fts as fts_module
from retrieve import hybrid


@dataclass
class RetrieveOptions:
    collection: str = "mc_chunks"
    fts_db: str = ""
    candidates: int = 30
    top: int = 6
    doc_type: str = ""
    max_per_doc: int = 2
    rerank_pool: int = 0  # >0 时先取这么多篇文档去重排
    rerank_keep: int = 0  # 重排后保留多少块进最终结果（0 = 用 top * 2）
    rerank_blend: float = 0.5  # 重排名次与原 RRF 名次的加权（1 = 只信重排）
    extra: dict = field(default_factory=dict)


def milvus_hits(store, collection: str, vector: list[float], candidates: int, expr: str) -> list[dict]:
    """Milvus REST v2 的命中是平铺字典，字段和 gRPC 的 ``entity`` 不一样，这里统一成扁平结构。"""
    raw = store.search(collection, vector, limit=candidates, expr=expr)
    hits: list[dict] = []
    for hit in raw:
        entity = (hit.get("entity") if isinstance(hit, dict) else None) or hit or {}
        if not entity.get("doc_id") or not (entity.get("chunk_id") or entity.get("id")):
            # 没有 doc_id/chunk_id 的命中会在融合阶段变成假文档，直接丢
            continue
        hits.append(
            {
                "chunk_id": str(entity.get("chunk_id") or entity.get("id") or ""),
                "doc_id": str(entity.get("doc_id") or ""),
                "doc_type": str(entity.get("doc_type") or ""),
                "title": str(entity.get("title") or ""),
                "heading_text": str(entity.get("heading_text") or ""),
                "url": str(entity.get("url") or ""),
                "char_count": entity.get("char_count") or 0,
                "score": hit.get("distance") if isinstance(hit, dict) else 0.0,
                # 余弦相似度单独留一份：融合阶段 hybrid.fuse 会把 ``score`` 覆盖成 RRF 分，
                # 而 Agent 判断"这条资料够不够可信"要看的是稠密相似度本身。
                "dense_score": float(hit.get("distance") or 0.0) if isinstance(hit, dict) else 0.0,
            }
        )
    return hits


def hybrid_retrieve(question: str, embed_client, store, options: RetrieveOptions, reranker=None,
                    sparse_hits: list[dict] | None = None) -> list[dict]:
    """返回块级命中（含 ``text``），已按重排/融合分排序并按文档去重。

    ``sparse_hits`` 是 bge-m3 稀疏那一路的命中（``retrieve/sparse.py``），可不传；
    传了就和稠密、词法三路做 RRF。
    """
    expr = f'doc_type == "{options.doc_type}"' if options.doc_type else ""
    vector = embed_client.embed([question])[0]
    vec_hits = milvus_hits(store, options.collection, vector, options.candidates, expr)
    lex_hits = fts_module.search(
        question,
        limit=options.candidates,
        doc_type=options.doc_type or None,
        db_path=options.fts_db,
    )

    pool = options.rerank_pool or 0
    fused_top = max(pool, options.top * 4) if pool else options.top * 4
    lists = [vec_hits, lex_hits]
    weights = [1.0, 1.0]
    if sparse_hits:
        lists.append(sparse_hits)
        weights.append(float(options.extra.get("sparse_weight", 1.2)))
    fused = hybrid.fuse(lists, weights=weights, top=fused_top, dedupe=None, query=question)
    fused = apply_rerank(fused, options, reranker, question)
    return select_and_trim(fused, options)


def multi_retrieve(question: str, embed_client, store, options: RetrieveOptions, reranker=None,
                   plan=None, sparse_hits: list[dict] | None = None) -> list[dict]:
    """多查询检索：按 ``retrieve/query.py`` 的计划跑 2~3 路召回再融合。

    ``plan`` 为空或策略为 ``direct`` 时，退化成一次普通 ``hybrid_retrieve``。
    每一路都按文档去重后再融合——不然同一篇长教程的相邻块会占满多路结果，
    融合分被"块多"的文档刷上去（这个坑在重排阶段踩过一次）。
    """
    if plan is None or plan.strategy == "direct" or len(plan.queries) <= 1:
        return hybrid_retrieve(question, embed_client, store, options, reranker, sparse_hits=sparse_hits)

    hit_lists: list[list[dict]] = []
    weights: list[float] = []
    for index, (sub_query, weight) in enumerate(plan.queries):
        # 稀疏那一路只挂在原始问题上：改写出来的问句没有对应的稀疏权重
        hits = hybrid_retrieve(sub_query, embed_client, store, options, None,
                               sparse_hits=sparse_hits if index == 0 else None)
        if hits:
            hit_lists.append(hits)
            weights.append(float(weight))
    if not hit_lists:
        return []
    if len(hit_lists) == 1:
        fused = hit_lists[0]
    else:
        fused = hybrid.fuse(hit_lists, weights=weights, top=max(options.candidates, options.top * 4),
                            dedupe=None, query=question)
    attach_texts(fused, options.fts_db)
    fused = apply_rerank(fused, options, reranker, question)
    return select_and_trim(fused, options)


def apply_rerank(fused: list[dict], options: RetrieveOptions, reranker, question: str) -> list[dict]:
    """文档级重排：先去文档级去重，只把前 ``rerank_pool`` 篇的代表块送进 cross-encoder。"""
    pool = options.rerank_pool or 0
    if reranker is None or pool <= 0 or not fused:
        return fused

    # 关键：**先在文档级去重，再重排**。直接拿前 N 个块去排，往往只覆盖七八篇文档
    # （同一篇的相邻块会连着出现），等于把"还剩哪些候选文档"这层信息扔掉了。
    doc_order: list[str] = []
    chunks_by_doc: dict[str, list[dict]] = {}
    for hit in fused:
        doc_id = hit.get("doc_id") or ""
        if doc_id not in chunks_by_doc:
            chunks_by_doc[doc_id] = []
            doc_order.append(doc_id)
        if len(chunks_by_doc[doc_id]) < max(1, options.max_per_doc):
            chunks_by_doc[doc_id].append(hit)

    head_docs = doc_order[:pool]
    tail_docs = doc_order[pool:]
    attach_texts([chunks_by_doc[doc_id][0] for doc_id in head_docs], options.fts_db)
    texts = [_rerank_text(chunks_by_doc[doc_id][0]) for doc_id in head_docs]
    ranked = reranker.rerank(question, texts, top_n=len(head_docs))
    rerank_rank = {head_docs[index]: rank for rank, (index, _score) in enumerate(ranked)}
    # 和原 RRF 名次做加权融合：纯按重排分排会把"整篇相关但代表块是表格/信息框"的文档
    # 一脚踢到后面（实测纯重排 R@1 反而从 61% 掉到 36%）。blend 越大越信重排。
    blend = max(0.0, min(1.0, options.rerank_blend))
    rrf_rank = {doc_id: rank for rank, doc_id in enumerate(head_docs)}
    scored = []
    for doc_id in head_docs:
        rerank_part = 1.0 / (rerank_rank.get(doc_id, pool) + 1)
        rrf_part = 1.0 / (rrf_rank[doc_id] + 1)
        chunks_by_doc[doc_id][0]["rerank_score"] = round(rerank_part, 4)
        scored.append((blend * rerank_part + (1.0 - blend) * rrf_part, doc_id))
    scored.sort(reverse=True)
    ordered_docs = [doc_id for _score, doc_id in scored] + tail_docs
    return [chunk for doc_id in ordered_docs for chunk in chunks_by_doc[doc_id]]


def select_and_trim(fused: list[dict], options: RetrieveOptions) -> list[dict]:
    """按文档限额挑块，补齐正文后截到 ``top``。"""
    keep = options.rerank_keep or options.top * 2
    picked: list[dict] = []
    per_doc: dict[str, int] = {}
    for hit in fused:
        doc_id = hit.get("doc_id") or ""
        if per_doc.get(doc_id, 0) >= options.max_per_doc:
            continue
        per_doc[doc_id] = per_doc.get(doc_id, 0) + 1
        picked.append(hit)
        if len(picked) >= max(keep, options.top):
            break

    attach_texts(picked, options.fts_db)
    return picked[: options.top] if options.top else picked


# ---------------------------------------------------------------------------
# 重排辅助
# ---------------------------------------------------------------------------
def _rerank_text(hit: dict, max_chars: int = 900) -> str:
    """喂给重排模型的文本：标题 + 小节 + 正文。

    带标题很关键——库里大量页面标题就是术语本身，模型看到 ``红石中继器 › 延迟信号``
    才知道这块和问题同主题，否则只在正文里找字面对应，容易把教程里"顺便提到"的段落顶上来。
    """
    header = hit.get("title") or ""
    if hit.get("heading_text"):
        header = f"{header} › {hit['heading_text']}" if header else str(hit["heading_text"])
    text = (hit.get("text") or "").strip()
    if len(text) > max_chars:
        text = text[:max_chars]
    return f"{header}\n{text}" if header else text


def _order_docs_by_rerank(hits: list[dict], doc_bonus: float = 0.05) -> list[dict]:
    """文档级聚合：每篇取它最高分的块，按文档分数排序，篇内再按块分排序。

    ``doc_bonus`` 奖励"同一篇还有第二块也高分"的情况（说明这篇整体相关），
    但权重远小于主分，避免长教程靠块多欺负短页面。
    """
    by_doc: dict[str, list[dict]] = {}
    for hit in hits:
        by_doc.setdefault(hit.get("doc_id") or "", []).append(hit)

    scored: list[tuple[float, str]] = []
    for doc_id, chunks in by_doc.items():
        chunks.sort(key=lambda h: h.get("rerank_score", 0.0), reverse=True)
        top = chunks[0].get("rerank_score", 0.0)
        second = chunks[1].get("rerank_score", 0.0) if len(chunks) > 1 else 0.0
        scored.append((top + doc_bonus * second, doc_id))
    scored.sort(reverse=True)

    ordered: list[dict] = []
    for _score, doc_id in scored:
        ordered.extend(by_doc[doc_id])
    return ordered


# ---------------------------------------------------------------------------
# 正文补齐：Milvus 只存元数据，正文统一回 sqlite 的 chunks 表取
# ---------------------------------------------------------------------------
def attach_texts(hits: list[dict], fts_db: str) -> None:
    """从 sqlite 的 chunks 表批量补正文，就地写入 ``text``。"""
    if not hits:
        return
    import sqlite3

    chunk_ids = [hit["chunk_id"] for hit in hits if hit.get("chunk_id") and not hit.get("text")]
    if not chunk_ids:
        return
    texts: dict[str, str] = {}
    conn = sqlite3.connect(f"file:{fts_db}?mode=ro", uri=True)
    try:
        for start in range(0, len(chunk_ids), 200):
            batch = chunk_ids[start : start + 200]
            marks = ",".join("?" * len(batch))
            for row in conn.execute(f"SELECT chunk_id, text FROM chunks WHERE chunk_id IN ({marks})", batch):
                texts[row[0]] = row[1] or ""
    finally:
        conn.close()
    for hit in hits:
        hit["text"] = texts.get(hit.get("chunk_id", ""), "")


# ---------------------------------------------------------------------------
# 父块回填：子块命中 → 整节正文（参考模板里的"子块找父块"）
# ---------------------------------------------------------------------------
def expand_parents(
    hits: list[dict],
    parents_db: str,
    max_chars: int = 2400,
) -> list[dict]:
    """把块级命中替换成它所属的父块（同一 document 的同一小节）。

    为什么要有这一步：子块只有 500 字上下，答案经常横跨同一小节的两三块
    （比如"合成方式"在上一块、"用途"在下一块），只喂子块会让模型答一半。
    这里按父块去重（同一小节只出现一次），并按 ``max_chars`` 截窗口——
    窗口以命中的子块为中心，保证命中内容一定在里面。
    """
    if not hits:
        return hits

    import sqlite3

    chunk_ids = [h.get("chunk_id") for h in hits if h.get("chunk_id")]
    if not chunk_ids:
        return hits

    mapping: dict[str, str] = {}
    parents: dict[str, dict] = {}
    conn = sqlite3.connect(f"file:{parents_db}?mode=ro", uri=True)
    try:
        for start in range(0, len(chunk_ids), 200):
            batch = chunk_ids[start : start + 200]
            marks = ",".join("?" * len(batch))
            for chunk_id, parent_id in conn.execute(
                f"SELECT chunk_id, parent_id FROM chunk_parent WHERE chunk_id IN ({marks})", batch
            ):
                mapping[chunk_id] = parent_id
        parent_ids = list(dict.fromkeys(mapping.values()))
        for start in range(0, len(parent_ids), 200):
            batch = parent_ids[start : start + 200]
            marks = ",".join("?" * len(batch))
            rows = conn.execute(
                f"SELECT parent_id, doc_id, doc_type, title, heading_path, url, text FROM parents"
                f" WHERE parent_id IN ({marks})",
                batch,
            )
            for parent_id, doc_id, doc_type, title, heading_path, url, text in rows:
                parents[parent_id] = {
                    "parent_id": parent_id,
                    "doc_id": doc_id,
                    "doc_type": doc_type,
                    "title": title,
                    "heading_path": heading_path,
                    "url": url,
                    "text": text or "",
                }
    finally:
        conn.close()

    expanded: list[dict] = []
    seen: set[str] = set()
    for hit in hits:
        parent = parents.get(mapping.get(hit.get("chunk_id", ""), ""))
        if not parent:
            expanded.append(hit)  # 没建父块的（老索引/孤儿块）原样保留
            continue
        if parent["parent_id"] in seen:
            continue
        seen.add(parent["parent_id"])
        body = parent["text"]
        if len(body) > max_chars:
            body = _window(body, hit.get("text") or "", max_chars)
        merged = dict(hit)
        merged.update(
            {
                "parent_id": parent["parent_id"],
                "heading_text": parent["heading_path"],
                "url": parent["url"] or hit.get("url", ""),
                "text": body,
                "parent_chars": parent_text_len(parent["text"]),
                "expanded": True,
            }
        )
        expanded.append(merged)
    return expanded


def parent_text_len(text: str) -> int:
    return len(text or "")


def _window(text: str, anchor: str, max_chars: int) -> str:
    """在父块里以命中子块为中心取窗口，保证命中内容不丢。"""
    anchor = (anchor or "").strip()
    probe = anchor[:60]
    pos = text.find(probe) if probe else -1
    if pos < 0:
        return text[:max_chars]
    half = max(200, max_chars // 2)
    start = max(0, pos - half)
    end = min(len(text), start + max_chars)
    start = max(0, end - max_chars)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"
