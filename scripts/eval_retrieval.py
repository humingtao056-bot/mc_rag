"""召回评测：给定若干"问题 → 期望命中的文档"，算 Recall@K 与 MRR。

后端有两种：

- ``--backend local``：直接扫 ``vectors.f32``（慢，适合没有向量库时抽查）；
- ``--backend qdrant``：调 Qdrant 的 search 接口（快，线上用这个）。

用法::

    python scripts/eval_retrieval.py --backend local --top 10
    python scripts/eval_retrieval.py --backend qdrant --url http://127.0.0.1:6333 --collection mc_chunks

注意：期望命中的是 **doc_id**（整篇文档），一个文档会被切成多块，
只要 Top-K 里任意一块属于该文档就算命中。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from embed.client import EmbeddingClient, EmbeddingError  # noqa: E402


def load_queries(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def hit_rank(doc_ids: list[str], expected) -> int:
    """返回期望文档在结果里的名次（1 起），没命中返回 0。

    ``expected`` 可以是单个 doc_id，也可以是"可接受集合"（``expected_doc_ids``）。
    模组类问题只能按主题判定：主页正文只有一两千字，真正回答问题的往往是该模组的教程，
    只认主页会把"答对了"算成没命中。
    """
    if isinstance(expected, str):
        accepted = {expected}
    else:
        accepted = {item for item in expected if item}
    if not accepted:
        return 0
    for rank, doc_id in enumerate(doc_ids, start=1):
        if doc_id in accepted:
            return rank
    return 0


def run_local(queries: list[dict], client: EmbeddingClient, args) -> list[tuple[dict, list[str]]]:
    """纯 Python 暴力检索。

    逐个元素写循环在 7.5 万块 × 1024 维下要几分钟/条，这里把点积交给
    ``sum(map(mul, row, query))``——循环在 C 层跑，实测约快 10 倍。
    """
    import array
    import math
    from operator import mul

    with open(args.state, encoding="utf-8") as fh:
        state = json.load(fh)
    dim = int(state["dim"])
    rows = int(state["rows"])
    if args.limit:
        rows = min(rows, args.limit)

    vectors = array.array("f")
    with open(args.vectors, "rb") as fh:
        vectors.frombytes(fh.read(rows * dim * 4))
    with open(args.ids, encoding="utf-8") as fh:
        ids = [json.loads(line) for line in fh][:rows]

    norms = []
    for row in range(rows):
        offset = row * dim
        chunk = vectors[offset : offset + dim]
        norms.append(math.sqrt(sum(map(mul, chunk, chunk))) or 1.0)

    results: list[tuple[dict, list[str]]] = []
    for item in queries:
        vector = client.embed([item["query"]])[0]
        query_norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        scored: list[tuple[float, int]] = []
        for row in range(rows):
            offset = row * dim
            chunk = vectors[offset : offset + dim]
            scored.append((sum(map(mul, chunk, vector)) / (norms[row] * query_norm), row))
        scored.sort(reverse=True)
        doc_ids = [ids[row].get("doc_id", "") for _score, row in scored[: args.top]]
        results.append((item, doc_ids))
    return results

def run_qdrant(queries: list[dict], client: EmbeddingClient, args) -> list[tuple[dict, list[str]]]:
    from store.qdrant import QdrantStore

    store = QdrantStore(url=args.url, api_key=args.api_key)
    results: list[tuple[dict, list[str]]] = []
    for item in queries:
        vector = client.embed([item["query"]])[0]
        hits = store.search(args.collection, vector, limit=args.top, doc_type=args.doc_type or None)
        results.append((item, [str((hit.get("payload") or {}).get("doc_id", "")) for hit in hits]))
    return results


def run_milvus(queries: list[dict], client: EmbeddingClient, args) -> list[tuple[dict, list[str]]]:
    from store.milvus import MilvusStore

    store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
    expr = f'doc_type == "{args.doc_type}"' if args.doc_type else ""
    results: list[tuple[dict, list[str]]] = []
    for item in queries:
        vector = client.embed([item["query"]])[0]
        # 评测是文档级指标：多取一些再按 doc 去重，否则同一文档的相邻块会占满 Top-K
        hits = store.search(args.milvus_collection, vector, limit=args.top * 4, expr=expr)
        doc_ids: list[str] = []
        seen: set[str] = set()
        for hit in hits:
            # REST v2 的命中是平铺字典（字段 + distance + id），gRPC 风格才有 entity 子对象
            entity = hit.get("entity") if isinstance(hit, dict) else None
            entity = entity or hit or {}
            doc_id = str(entity.get("doc_id") or "")
            if not doc_id or doc_id in seen:
                continue
            seen.add(doc_id)
            doc_ids.append(doc_id)
            if len(doc_ids) >= args.top:
                break
        results.append((item, doc_ids))
    return results


def run_fts(queries: list[dict], args) -> list[tuple[dict, list[str]]]:
    from retrieve.fts import search

    results: list[tuple[dict, list[str]]] = []
    for item in queries:
        hits = search(item["query"], limit=args.top, doc_type=args.doc_type or None, db_path=args.fts_db)
        results.append((item, [hit["doc_id"] for hit in hits]))
    return results


def run_hybrid(queries: list[dict], client: EmbeddingClient, args) -> list[tuple[dict, list[str]]]:
    """向量 + 词法 RRF 融合，和 ``scripts/search.py --mode hybrid`` 同一套逻辑。"""
    from retrieve import fts as fts_module
    from retrieve import hybrid
    from retrieve.vector import VectorIndex

    index = VectorIndex(args.vectors, args.ids, args.state)
    results: list[tuple[dict, list[str]]] = []
    for item in queries:
        vector = client.embed([item["query"]])[0]
        vector_hits = index.search(vector, top=args.candidates, doc_type=args.doc_type or None)
        fts_hits = fts_module.search(
            item["query"], limit=args.candidates, doc_type=args.doc_type or None, db_path=args.fts_db
        )
        fused = hybrid.search(item["query"], vector_hits=vector_hits, fts_hits=fts_hits, top=args.top)
        results.append((item, [hit["doc_id"] for hit in fused]))
    return results


def run_milvus_hybrid(queries: list[dict], client: EmbeddingClient, args) -> list[tuple[dict, list[str]]]:
    """生产形态：Milvus 出稠密一路 + sqlite FTS 出词法一路，RRF 融合后按 doc 去重。"""
    from retrieve import fts as fts_module
    from retrieve import hybrid
    from store.milvus import MilvusStore

    store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
    expr = f'doc_type == "{args.doc_type}"' if args.doc_type else ""
    results: list[tuple[dict, list[str]]] = []
    for item in queries:
        vector = client.embed([item["query"]])[0]
        raw = store.search(args.milvus_collection, vector, limit=args.candidates, expr=expr)
        vector_hits = []
        for hit in raw:
            entity = hit.get("entity") if isinstance(hit, dict) else None
            entity = entity or (hit or {})
            if not entity.get("doc_id") or not (entity.get("chunk_id") or entity.get("id")):
                continue  # 没有 doc_id/chunk_id 的命中在按 doc 去重时会并成一个假文档
            vector_hits.append(
                {
                    "chunk_id": str(entity.get("chunk_id") or entity.get("id") or ""),
                    "doc_id": str(entity.get("doc_id") or ""),
                    "doc_type": str(entity.get("doc_type") or ""),
                    "title": str(entity.get("title") or ""),
                    "heading_text": str(entity.get("heading_text") or ""),
                    "url": str(entity.get("url") or ""),
                    "char_count": entity.get("char_count") or 0,
                    "score": hit.get("distance") if isinstance(hit, dict) else 0.0,
                }
            )
        fts_hits = fts_module.search(
            item["query"], limit=args.candidates, doc_type=args.doc_type or None, db_path=args.fts_db
        )
        fused = hybrid.search(
            item["query"], vector_hits=vector_hits, fts_hits=fts_hits, top=args.top * 4, dedupe="doc"
        )[: args.top]
        results.append((item, [hit["doc_id"] for hit in fused]))
    return results


def run_pipeline(queries: list[dict], client: EmbeddingClient, args) -> list[tuple[dict, list[str]]]:
    """生产链路：与 ``scripts/ask.py`` 共用 ``retrieve.pipeline.hybrid_retrieve``。

    ``--rerank-pool N`` 打开重排（先取 N 块、按 gte-rerank-v2 重排、再按文档去重）。
    评测和生产走同一份代码，数字才对得上。
    """
    from llm.chat import ChatClient
    from rerank.client import DashScopeReranker, LLMReranker, LocalReranker
    from retrieve import query as query_planner
    from retrieve.pipeline import RetrieveOptions, hybrid_retrieve, multi_retrieve
    from store.milvus import MilvusStore

    store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
    reranker = None
    if args.rerank_pool > 0:
        if args.rerank_provider == "local":
            reranker = LocalReranker()
        elif args.rerank_provider == "llm":
            chat = ChatClient(
                provider=args.rerank_llm_provider,
                api_key=os.environ.get("DEEPSEEK_API_KEY", "") if args.rerank_llm_provider == "deepseek" else os.environ.get("DASHSCOPE_API_KEY", ""),
                model=args.rerank_model,
            )
            reranker = LLMReranker(chat, max_candidates=args.rerank_pool, snippet_chars=args.rerank_snippet)
        else:
            balance_key = os.environ.get("MC_RAG_RERANK_KEY") or os.environ.get("DASHSCOPE_API_KEY", "")
            reranker = DashScopeReranker(balance_key, model=args.rerank_model)

    strategy = getattr(args, "strategy", "direct") or "direct"
    planner_chat = None
    if strategy != "direct":
        key = args.llm_key or (
            os.environ.get("DEEPSEEK_API_KEY", "") if args.llm_provider == "deepseek"
            else os.environ.get("DASHSCOPE_API_KEY", "")
        )
        planner_chat = ChatClient(provider=args.llm_provider, api_key=key, model=args.llm_model or None)

    results: list[tuple[dict, list[str]]] = []
    sparse_index = None
    sparse_client = None
    sparse_table: dict[str, dict] = {}
    if getattr(args, "use_sparse", False):
        from retrieve.sparse import SparseClient, SparseIndex

        sparse_index = SparseIndex(getattr(args, "sparse_db", ""))
        if getattr(args, "sparse_weights", ""):
            with open(args.sparse_weights, encoding="utf-8") as fh:
                sparse_table = json.load(fh).get("queries", {})
        else:
            sparse_client = SparseClient(getattr(args, "sparse_url", ""))

    for item in queries:
        options = RetrieveOptions(
            collection=args.milvus_collection,
            fts_db=args.fts_db,
            candidates=args.candidates,
            top=args.top,
            doc_type=args.doc_type,
            max_per_doc=args.max_per_doc,
            rerank_pool=args.rerank_pool,
            rerank_blend=args.rerank_blend,
            extra={"sparse_weight": getattr(args, "sparse_weight", 1.2)},
        )
        plan = (
            query_planner.plan(item["query"], planner_chat, strategy=strategy,
                               extra_weight=getattr(args, "strategy_weight", 0.4))
            if strategy != "direct" else None
        )
        sparse_hits = None
        if sparse_index is not None:
            if sparse_table:
                weights = {int(k): float(v) for k, v in sparse_table.get(item["query"], {}).items()}
            else:
                weights = sparse_client.encode(item["query"])
            sparse_hits = sparse_index.search(weights, limit=args.candidates, fts_db=args.fts_db)
        hits = multi_retrieve(item["query"], client, store, options, reranker, plan=plan,
                              sparse_hits=sparse_hits)
        results.append((item, [hit["doc_id"] for hit in hits]))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="召回评测")
    parser.add_argument("--queries", default=os.path.join(config.DATA_DIR, "eval_queries.jsonl"))
    parser.add_argument(
        "--backend",
        choices=("local", "qdrant", "fts", "milvus", "milvus-hybrid", "hybrid", "pipeline"),
        default="local",
    )
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--max-per-doc", type=int, default=2, help="pipeline 后端：一篇最多留几块")
    parser.add_argument("--rerank-pool", type=int, default=0, help="pipeline 后端：取前 N 块做重排（0 = 不重排）")
    parser.add_argument(
        "--rerank-provider", choices=("local", "dashscope", "llm"), default="local", help="dashscope=gte-rerank，llm=对话模型 listwise"
    )
    parser.add_argument("--rerank-llm-provider", choices=("deepseek", "dashscope"), default="deepseek")
    parser.add_argument("--rerank-blend", type=float, default=0.5, help="重排分与 RRF 名次的加权（1=只信重排）")
    parser.add_argument("--rerank-snippet", type=int, default=700, help="llm 重排时每条候选截多少字")
    parser.add_argument("--rerank-model", default=os.environ.get("MC_RAG_RERANK_MODEL", "gte-rerank-v2"))
    parser.add_argument("--doc-type", default="", help="只检索某类内容（qdrant/fts/milvus 后端）")
    parser.add_argument(
        "--strategy", choices=("direct", "hyde", "subquery", "backtrack", "auto"), default="direct",
        help="pipeline 后端：查询策略（需要 --llm-key 或 DEEPSEEK_API_KEY）",
    )
    parser.add_argument("--llm-provider", choices=("deepseek", "dashscope"), default="deepseek")
    parser.add_argument("--llm-model", default="", help="查询改写用的对话模型（默认取 provider 预设）")
    parser.add_argument("--llm-key", default="", help="查询改写用的 key（默认读 provider 对应的环境变量）")
    parser.add_argument("--strategy-weight", type=float, default=0.4,
                        help="改写 query 在融合里的权重（默认 0.4）")
    parser.add_argument("--use-sparse", action="store_true", help="加上 bge-m3 稀疏那一路")
    parser.add_argument("--sparse-url", default=os.environ.get("MC_RAG_SPARSE_URL", "http://127.0.0.1:8100/sparse"))
    parser.add_argument("--sparse-db", default=os.path.join(config.DATA_DIR, "sparse.sqlite3"))
    parser.add_argument("--sparse-weight", type=float, default=1.2, help="稀疏那一路在 RRF 里的权重")
    parser.add_argument("--sparse-weights", default="",
                        help="预计算的查询稀疏权重（scripts/precompute_query_sparse.py 的产物），给了就不走服务")
    parser.add_argument("--fts-db", default=os.path.join(config.DATA_DIR, "fts.sqlite3"))
    parser.add_argument("--milvus-uri", default=os.environ.get("MC_RAG_MILVUS_URI", "http://127.0.0.1:19530"))
    parser.add_argument("--milvus-db", default=os.environ.get("MC_RAG_MILVUS_DB", "mc_rag"))
    parser.add_argument("--milvus-collection", default="mc_chunks")
    parser.add_argument("--vectors", default=os.path.join(config.DATA_DIR, "vectors", "vectors.f32"))
    parser.add_argument("--ids", default=os.path.join(config.DATA_DIR, "vectors", "ids.jsonl"))
    parser.add_argument("--state", default=os.path.join(config.DATA_DIR, "vectors", "embed_state.json"))
    parser.add_argument("--url", default=os.environ.get("MC_RAG_QDRANT_URL", "http://127.0.0.1:6333"))
    parser.add_argument("--qdrant-key", dest="api_key", default=os.environ.get("MC_RAG_QDRANT_KEY", ""))
    parser.add_argument("--collection", default="mc_chunks")
    parser.add_argument("--limit", type=int, default=0, help="local 后端只扫前 N 行")
    parser.add_argument("--candidates", type=int, default=30, help="hybrid 后端每路先取多少条再融合")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("MC_RAG_EMBED_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    parser.add_argument(
        "--api-key",
        dest="embed_key",
        default=os.environ.get("MC_RAG_EMBED_KEY") or os.environ.get("DASHSCOPE_API_KEY", ""),
    )
    parser.add_argument(
        "--model", default=os.environ.get("MC_RAG_EMBED_MODEL") or "text-embedding-v4"
    )
    args = parser.parse_args()

    queries = load_queries(args.queries)
    if args.backend == "fts":
        results = run_fts(queries, args)
    else:
        client = EmbeddingClient(
            base_url=args.base_url, api_key=args.embed_key, model=args.model, batch_size=8
        )
        try:
            client.probe()
        except EmbeddingError as exc:
            print(f"Embeddings 接口不可用：{exc}")
            return 1
        if args.backend == "local":
            results = run_local(queries, client, args)
        elif args.backend == "hybrid":
            results = run_hybrid(queries, client, args)
        elif args.backend == "milvus":
            results = run_milvus(queries, client, args)
        elif args.backend == "milvus-hybrid":
            results = run_milvus_hybrid(queries, client, args)
        elif args.backend == "pipeline":
            results = run_pipeline(queries, client, args)
        else:
            results = run_qdrant(queries, client, args)

    ranks = [
        hit_rank(doc_ids, item.get("expected_doc_ids") or item["expected_doc_id"])
        for item, doc_ids in results
    ]
    total = len(ranks)
    print(f"查询 {total} 条，Top-{args.top}，后端 {args.backend}\n")
    for k in (1, 3, 5, 10):
        if k > args.top:
            continue
        hits = sum(1 for rank in ranks if rank and rank <= k)
        print(f"Recall@{k}: {hits}/{total} = {hits / total:.1%}")
    mrr = sum(1.0 / rank for rank in ranks if rank) / total
    print(f"MRR:      {mrr:.3f}\n")

    misses = [(item, doc_ids) for (item, doc_ids), rank in zip(results, ranks) if not rank]
    if misses:
        print(f"未命中 {len(misses)} 条：")
        for item, doc_ids in misses:
            accepted = item.get("expected_doc_ids")
            target = item["expected_doc_id"] if not accepted else f"{item['expected_doc_id']}（或同族 {len(accepted)} 篇）"
            print(f"  - {item['query']}")
            print(f"    期望 {target}，实际 {doc_ids[:3]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
