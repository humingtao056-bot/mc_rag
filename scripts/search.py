"""命令行检索：向量 / 词法 / 混合，三种模式一把梭。

    python scripts/search.py "怎么让刷怪笼一直刷怪"
    python scripts/search.py "红石中继器" --mode fts
    python scripts/search.py "光影怎么装" --mode hybrid --doc-type shader --show-text
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from base.config import config  # noqa: E402
from retrieve import fts, hybrid, vector  # noqa: E402


def build_client(args):
    from embed.client import EmbeddingClient

    api_key = os.environ.get("MC_RAG_EMBED_KEY") or os.environ.get("DASHSCOPE_API_KEY", "")
    if not api_key:
        raise SystemExit("缺少 MC_RAG_EMBED_KEY / DASHSCOPE_API_KEY")
    return EmbeddingClient(
        base_url=args.base_url,
        api_key=api_key,
        model=args.model,
        batch_size=1,
        timeout=60,
        retries=3,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="检索 chunks")
    parser.add_argument("query")
    parser.add_argument("--mode", choices=["vector", "fts", "hybrid"], default="hybrid")
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--candidates", type=int, default=30, help="每路先取多少条再融合")
    parser.add_argument("--doc-type", default=None)
    parser.add_argument("--show-text", action="store_true", help="打印命中的正文片段")
    parser.add_argument("--group-doc", action="store_true", help="同一篇文档只显示排名最靠前的一块")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--base-url", default="https://dashscope.aliyuncs.com/compatible-mode/v1")
    parser.add_argument("--model", default="text-embedding-v4")
    parser.add_argument("--db", default=os.path.join("data", "fts.sqlite3"))
    parser.add_argument("--index-state", default=os.path.join("data", "vectors", "embed_state.json"))
    args = parser.parse_args()

    vector_hits: list[dict] = []
    fts_hits: list[dict] = []

    if args.mode in ("vector", "hybrid"):
        index = vector.VectorIndex(state_path=args.index_state)
        qvec = build_client(args).embed([args.query])[0]
        vector_hits = index.search(qvec, top=args.candidates, doc_type=args.doc_type)
    if args.mode in ("fts", "hybrid"):
        fts_hits = fts.search(args.query, limit=args.candidates, doc_type=args.doc_type, db_path=args.db)

    if args.mode == "vector":
        hits = vector_hits
    elif args.mode == "fts":
        hits = fts_hits
    else:
        hits = hybrid.search(args.query, vector_hits=vector_hits, fts_hits=fts_hits, top=args.candidates)
    hits = hits[: args.candidates if args.mode == "hybrid" else args.top]
    if args.group_doc:
        grouped: list[dict] = []
        seen_docs: set[str] = set()
        for hit in hits:
            doc_id = hit.get("doc_id", "")
            if doc_id in seen_docs:
                continue
            seen_docs.add(doc_id)
            grouped.append(hit)
        hits = grouped
    hits = hits[: args.top]

    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return 0

    if not hits:
        print("（没有命中）")
        return 1
    for rank, hit in enumerate(hits, start=1):
        source = "+".join(hit.get("sources") or []) or args.mode
        print(f"{rank}. [{hit.get('doc_type')}/{source}] {hit.get('title')}  score={hit.get('score')}")
        print(f"   {hit.get('heading_text') or '—'}  {hit.get('url', '')}")
        if args.show_text:
            snippet = hit.get("snippet") or ""
            if not snippet:
                snippet = ""
            print("   " + snippet[:200].replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
