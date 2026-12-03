"""答案级评测：检索 → 生成 → 用大模型当裁判，衡量"答案对不对、引用准不准"。

检索评测只回答"正确文档有没有进 Top-K"；这里回答更靠后的三个问题：

    1. 答案有没有回答提问（answered）
    2. 答案的每一句能不能在被引用的片段里找到依据（supported）
    3. 引用到的文档是不是标注的标准答案（citation_hit）

裁判用 DeepSeek（temperature=0），要求输出 JSON，避免"看起来很有道理"的主观打分。

用法：
    python scripts/eval_answers.py --limit 24                      # 父块回填开（默认）
    python scripts/eval_answers.py --limit 24 --no-parent-expand   # 对照组
    python scripts/eval_answers.py --limit 24 --answers-only        # 只看生成，不裁判
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PROJECT_ROOT, "scripts"))
sys.path.insert(0, PROJECT_ROOT)

import ask as ask_mod  # noqa: E402
from base.logger import setup_logger  # noqa: E402
from embed.client import EmbeddingClient  # noqa: E402
from llm.chat import ChatClient, ChatError  # noqa: E402
from retrieve.pipeline import (  # noqa: E402
    RetrieveOptions,
    attach_texts,
    expand_parents,
    hybrid_retrieve,
    multi_retrieve,
)
from store.milvus import MilvusStore  # noqa: E402

logger = setup_logger()

JUDGE_SYSTEM = """你是严格的评测员。用户问了一个 Minecraft 相关问题，助手给出了答案，并附上若干检索片段
（片段里带 [n] 编号，答案里也用 [n] 标注依据）。请判断三件事，输出 JSON，不要输出其它文字：

{"answered": 0或1, "supported": 0或1, "citation_ok": 0或1, "reason": "不超过40字"}

判定标准（只看片段，不要用你自己的知识补全）：
- answered：答案是否真正回答了问题。如实说"资料不足"且片段里确实没有，算 1；答非所问算 0。
- supported：答案的关键结论能否在【全部片段】里找到依据。有编造、或超出片段的推断算 0。
- citation_ok：答案标注的 [n] 是否指向真正支撑该结论的片段。标错编号、该标而不标、或引用了不含该信息的片段算 0。
"""

JUDGE_USER = """【问题】
{question}

【答案】
{answer}

【检索到的全部片段】
{snippets}
"""

JSON_RE = re.compile(r"\{[^{}]*\}", re.S)


def load_queries(path: str, limit: int) -> list[dict]:
    items: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items[:limit] if limit else items


def expected_ids(item: dict) -> set[str]:
    if item.get("expected_doc_ids"):
        return set(item["expected_doc_ids"])
    return {item["expected_doc_id"]} if item.get("expected_doc_id") else set()


def judge(client: ChatClient, question: str, answer: str, sources: list[dict], max_snippet: int) -> dict:
    snippets = []
    for src in sources:
        body = (src.get("text") or "")[:max_snippet]
        snippets.append(f"[{src['index']}] {src['title']} › {src.get('heading_text', '')}\n{body}")
    payload = JUDGE_USER.format(
        question=question, answer=answer, snippets="\n\n".join(snippets) or "（没有检索到片段）"
    )
    try:
        reply = client.chat(
            [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": payload}],
            temperature=0.0,
            max_tokens=200,
        )
    except ChatError as exc:
        logger.warning("裁判调用失败：%s", exc)
        return {"answered": None, "supported": None, "citation_ok": None, "reason": f"judge error: {exc}"}
    text = reply["text"]
    match = JSON_RE.search(text)
    if not match:
        return {"answered": None, "supported": None, "citation_ok": None, "reason": text[:80]}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {"answered": None, "supported": None, "citation_ok": None, "reason": text[:80]}
    return {
        "answered": int(data.get("answered") or 0),
        "supported": int(data.get("supported") or 0),
        "citation_ok": int(data.get("citation_ok") or 0),
        "reason": str(data.get("reason", ""))[:80],
    }


def build_answer(question: str, embed, store, args) -> dict:
    options = RetrieveOptions(
        collection=args.collection,
        fts_db=args.fts_db,
        candidates=args.candidates,
        top=args.top,
        max_per_doc=args.max_per_doc,
        extra={"sparse_weight": getattr(args, "sparse_weight", 0.8)},
    )
    started = time.time()
    plan = None
    strategy = getattr(args, "strategy", "direct") or "direct"
    if strategy != "direct":
        from retrieve import query as query_planner

        planner = ask_mod._make_chat(args)
        plan = query_planner.plan(question, planner, strategy=strategy,
                                  extra_weight=getattr(args, "strategy_weight", 0.4))
    sparse_hits = None
    if getattr(args, "use_sparse", False):
        from retrieve.sparse import SparseClient, SparseIndex

        table = getattr(args, "_sparse_table", None) or {}
        if table:
            raw = table.get(question, {})
            weights = {int(k): float(v) for k, v in raw.items()}
        else:
            weights = SparseClient(getattr(args, "sparse_url", "")).encode(question)
        sparse_hits = SparseIndex(getattr(args, "sparse_db", "")).search(
            weights, limit=args.candidates, fts_db=args.fts_db)
    hits = multi_retrieve(question, embed, store, options, plan=plan, sparse_hits=sparse_hits)
    if hits:
        attach_texts(hits, args.fts_db)
        if args.parent_expand:
            hits = expand_parents(hits, args.parents_db, max_chars=args.parent_chars)
    retrieve_ms = int((time.time() - started) * 1000)

    context, sources = ask_mod.build_context(hits, args.max_chunk_chars, args.max_context_chars)
    messages = [
        {"role": "system", "content": ask_mod.SYSTEM_PROMPT},
        {"role": "user", "content": ask_mod.USER_TEMPLATE.format(
            context=context or "（没有检索到相关内容）", question=question)},
    ]
    started = time.time()
    reply = ask_mod._make_chat(args).chat(messages, max_tokens=args.max_tokens)
    gen_ms = int((time.time() - started) * 1000)
    cited, _unused = ask_mod.parse_citations(reply["text"], sources)
    return {
        "answer": reply["text"],
        "cited": cited,
        "sources": sources,
        "context_chars": len(context),
        "retrieve_ms": retrieve_ms,
        "gen_ms": gen_ms,
        "tokens": (reply.get("usage") or {}).get("total_tokens"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="答案级评测（生成 + LLM 裁判）")
    parser.add_argument("--queries", default=os.path.join(config_path(), "eval_queries.jsonl"))
    parser.add_argument("--limit", type=int, default=24, help="评测多少条（控制成本，默认 24）")
    parser.add_argument("--top", type=int, default=4)
    parser.add_argument("--candidates", type=int, default=30)
    parser.add_argument("--max-per-doc", type=int, default=2)
    parser.add_argument("--strategy", choices=("direct", "hyde", "subquery", "backtrack", "auto"),
                        default="direct", help="查询策略（会多花一次对话模型调用）")
    parser.add_argument("--strategy-weight", type=float, default=0.4)
    parser.add_argument("--use-sparse", action="store_true", help="加上 bge-m3 稀疏那一路")
    parser.add_argument("--sparse-url", default=os.environ.get("MC_RAG_SPARSE_URL", "http://127.0.0.1:8103/sparse"))
    parser.add_argument("--sparse-db", default=os.path.join(PROJECT_ROOT, "data", "sparse.sqlite3"))
    parser.add_argument("--sparse-weight", type=float, default=0.8, help="稀疏那一路在 RRF 里的权重")
    parser.add_argument("--sparse-weights", default="",
                        help="预计算的查询稀疏权重 JSON（scripts/precompute_query_sparse.py）")
    parser.add_argument("--max-chunk-chars", type=int, default=1200)
    parser.add_argument("--max-context-chars", type=int, default=9000)
    parser.add_argument("--parent-expand", dest="parent_expand", action="store_true", default=False,
                        help="把子块扩展成整节（默认关闭，与 ask.py 一致）")
    parser.add_argument("--no-parent-expand", dest="parent_expand", action="store_false")
    parser.add_argument("--parents-db", default=os.path.join(PROJECT_ROOT, "data", "parents.sqlite3"))
    parser.add_argument("--parent-chars", type=int, default=2400)
    parser.add_argument("--collection", default="mc_chunks_bgem3")
    parser.add_argument("--fts-db", default=os.path.join(PROJECT_ROOT, "data", "fts.sqlite3"))
    parser.add_argument("--milvus-uri", default="http://127.0.0.1:19530")
    parser.add_argument("--milvus-db", default="default")
    parser.add_argument("--embed-base-url", default="http://127.0.0.1:8100/v1")
    parser.add_argument("--embed-model", default="bge-m3")
    parser.add_argument("--embed-key", default="local")
    parser.add_argument("--provider", choices=("deepseek", "dashscope"), default="deepseek")
    parser.add_argument("--model", default="")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--max-tokens", type=int, default=1200)
    parser.add_argument("--judge-model", default="", help="裁判模型；默认同 --model")
    parser.add_argument("--judge-snippet", type=int, default=600, help="裁判看到的每条引用截断")
    parser.add_argument("--answers-only", action="store_true", help="不调用裁判，只生成答案")
    parser.add_argument("--out", default=os.path.join(PROJECT_ROOT, "logs", "eval_answers.json"))
    args = parser.parse_args()

    if args.use_sparse and args.sparse_weights and os.path.exists(args.sparse_weights):
        with open(args.sparse_weights, encoding="utf-8") as fh:
            args._sparse_table = json.load(fh).get("queries", {})
        logger.info("稀疏权重读自 %s（%d 条）", args.sparse_weights, len(args._sparse_table))

    queries = load_queries(args.queries, args.limit)
    if not queries:
        logger.error("评测集为空：%s", args.queries)
        return 1

    embed = EmbeddingClient(base_url=args.embed_base_url, model=args.embed_model, api_key=args.embed_key)
    store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
    judge_client = ChatClient(provider=args.provider, api_key=args.api_key, base_url=args.base_url,
                              model=args.judge_model or args.model, temperature=0.0)

    rows: list[dict] = []
    stat = {"total": 0, "answered": 0, "supported": 0, "citation_ok": 0, "citation_hit": 0,
            "has_answer": 0, "context_chars": 0, "tokens": 0, "retrieve_ms": 0, "gen_ms": 0}

    for index, item in enumerate(queries, 1):
        question = item["query"]
        gold = expected_ids(item)
        try:
            result = build_answer(question, embed, store, args)
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
            logger.warning("[%d/%d] 生成失败：%s (%s)", index, len(queries), question, exc)
            continue

        cited_docs = {src["doc_id"] for src in result["cited"]}
        citation_hit = 1 if (gold & cited_docs) else 0
        row = {
            "query": question,
            "answer": result["answer"],
            "cited": [src["doc_id"] for src in result["cited"]],
            "citation_hit": citation_hit,
            "context_chars": result["context_chars"],
            "tokens": result["tokens"],
            "retrieve_ms": result["retrieve_ms"],
            "gen_ms": result["gen_ms"],
        }
        if not args.answers_only:
            verdict = judge(judge_client, question, result["answer"], result["sources"], args.judge_snippet)
            row.update(verdict)
            stat["answered"] += int(verdict.get("answered") or 0) if verdict.get("answered") is not None else 0
            stat["supported"] += int(verdict.get("supported") or 0) if verdict.get("supported") is not None else 0
            stat["citation_ok"] += int(verdict.get("citation_ok") or 0) if verdict.get("citation_ok") is not None else 0
        stat["total"] += 1
        stat["citation_hit"] += citation_hit
        stat["has_answer"] += 1 if result["answer"].strip() else 0
        stat["context_chars"] += result["context_chars"]
        stat["tokens"] += result["tokens"] or 0
        stat["retrieve_ms"] += result["retrieve_ms"]
        stat["gen_ms"] += result["gen_ms"]
        rows.append(row)
        flag = "" if citation_hit else "  ← 引用未命中标准答案"
        logger.info("[%d/%d] %s | 引用命中 %s | 上下文 %d 字%s",
                    index, len(queries), question[:28], "✓" if citation_hit else "✗",
                    result["context_chars"], flag)

    n = max(stat["total"], 1)
    summary = {
        "parent_expand": args.parent_expand,
        "queries": stat["total"],
        "citation_hit_rate": round(stat["citation_hit"] / n, 4),
        "citation_ok_rate": round(stat["citation_ok"] / n, 4),
        "answered_rate": round(stat["answered"] / n, 4),
        "supported_rate": round(stat["supported"] / n, 4),
        "avg_context_chars": round(stat["context_chars"] / n, 1),
        "avg_tokens": round(stat["tokens"] / n, 1),
        "avg_retrieve_ms": round(stat["retrieve_ms"] / n, 1),
        "avg_gen_ms": round(stat["gen_ms"] / n, 1),
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"summary": summary, "rows": rows}, fh, ensure_ascii=False, indent=2)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    logger.info("明细已写入 %s", args.out)
    return 0


def config_path() -> str:
    from base.config import config

    return config.DATA_DIR


if __name__ == "__main__":
    sys.exit(main())
