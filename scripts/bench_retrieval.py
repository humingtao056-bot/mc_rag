"""分阶段计时：一次检索到底花在哪。

用法：先起 8100 嵌入服务 + Milvus，再跑
    python scripts/bench_retrieval.py --n 20
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from embed.client import EmbeddingClient
from retrieve import fts as fts_mod
from retrieve import hybrid as hybrid_mod
from retrieve.pipeline import RetrieveOptions, attach_texts, milvus_hits
from store.milvus import MilvusStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(int(round(q * (len(ordered) - 1))), len(ordered) - 1)
    return ordered[idx]


def main() -> int:
    parser = argparse.ArgumentParser(description="检索链路分阶段计时")
    parser.add_argument("--n", type=int, default=20, help="取前 N 条评测问题")
    parser.add_argument("--collection", default="mc_chunks_bgem3")
    parser.add_argument("--embed-base-url", default="http://127.0.0.1:8100/v1")
    parser.add_argument("--embed-model", default="bge-m3")
    parser.add_argument("--candidates", type=int, default=30)
    parser.add_argument("--top", type=int, default=6)
    args = parser.parse_args()

    embed = EmbeddingClient(base_url=args.embed_base_url, api_key="local", model=args.embed_model)
    store = MilvusStore("http://127.0.0.1:19530", db_name="default")
    fts_db = os.path.join(ROOT, "data", "fts.sqlite3")

    questions = []
    with open(os.path.join(ROOT, "data", "eval_queries.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                questions.append(json.loads(line)["query"])
    questions = questions[: args.n]

    options = RetrieveOptions(collection=args.collection, fts_db=fts_db,
                              candidates=args.candidates, top=args.top, max_per_doc=2)
    expr = ""

    stages = {k: [] for k in ("embed", "milvus", "fts", "fuse", "attach", "total")}
    for question in questions:
        t0 = time.perf_counter()
        vector = embed.embed([question])[0]
        t1 = time.perf_counter()
        vec_hits = milvus_hits(store, options.collection, vector, options.candidates, expr)
        t2 = time.perf_counter()
        fts_hits = fts_mod.search(question, limit=options.candidates, db_path=fts_db)
        t3 = time.perf_counter()
        fused = hybrid_mod.fuse([vec_hits, fts_hits], weights=[1.0, 1.0],
                                top=options.top * 4, dedupe=None, query=question)
        t4 = time.perf_counter()
        hits = fused[: options.top]
        attach_texts(hits, fts_db)
        t5 = time.perf_counter()

        stages["embed"].append((t1 - t0) * 1000)
        stages["milvus"].append((t2 - t1) * 1000)
        stages["fts"].append((t3 - t2) * 1000)
        stages["fuse"].append((t4 - t3) * 1000)
        stages["attach"].append((t5 - t4) * 1000)
        stages["total"].append((t5 - t0) * 1000)

    print(f"\n{len(questions)} 条问题，单次检索耗时（ms）")
    print(f"{'阶段':<10}{'均值':>9}{'p50':>9}{'p90':>9}")
    for key in ("embed", "milvus", "fts", "fuse", "attach", "total"):
        values = stages[key]
        print(f"{key:<10}{statistics.mean(values):9.1f}{pct(values, 0.5):9.1f}{pct(values, 0.9):9.1f}")

    # 预热后再测一轮：第一次请求会带上建连成本
    warm: list[float] = []
    for question in questions:
        t0 = time.perf_counter()
        vector = embed.embed([question])[0]
        vec_hits = milvus_hits(store, options.collection, vector, options.candidates, expr)
        fts_hits = fts_mod.search(question, limit=options.candidates, db_path=fts_db)
        hits = hybrid_mod.fuse([vec_hits, fts_hits], weights=[1.0, 1.0],
                               top=options.top * 4, dedupe=None, query=question)[: options.top]
        attach_texts(hits, fts_db)
        warm.append((time.perf_counter() - t0) * 1000)
    print(f"\n预热后整条检索：均值 {statistics.mean(warm):.1f} ms / p50 {pct(warm, 0.5):.1f} / "
          f"p90 {pct(warm, 0.9):.1f}")

    out = os.path.join(ROOT, "logs", "bench_retrieval.json")
    json.dump({k: v for k, v in stages.items()} | {"warm_total": warm},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"明细：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
