"""不依赖向量库的暴力检索，用来验证向量文件和召回质量。

把 ``vectors.f32`` 全量读进内存，与查询向量算余弦相似度，打印 Top-K。
7.5 万 × 1024 维在纯 Python 里约 1 分钟一次，只适合离线抽查；
线上检索请用向量库。

用法::

    set MC_RAG_EMBED_KEY=sk-xxx
    python scripts/search_local.py "红石中继器怎么延迟信号" --base-url https://dashscope.aliyuncs.com/compatible-mode/v1 --model text-embedding-v4
    python scripts/search_local.py "刷怪塔" --limit 20000 --top 5   # 只扫前 2 万行，快
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from embed.client import EmbeddingClient, EmbeddingError  # noqa: E402


def load_vectors(path: str, dim: int, limit: int = 0) -> array.array:
    vectors = array.array("f")
    with open(path, "rb") as fh:
        while True:
            block = fh.read(dim * 4 * 512)
            if not block:
                break
            vectors.frombytes(block)
            if limit and len(vectors) // dim >= limit:
                break
    if limit:
        del vectors[limit * dim :]
    return vectors


def main() -> int:
    parser = argparse.ArgumentParser(description="本地暴力向量检索")
    parser.add_argument("query", help="查询文本")
    parser.add_argument("--vectors", default=os.path.join(config.DATA_DIR, "vectors", "vectors.f32"))
    parser.add_argument("--ids", default=os.path.join(config.DATA_DIR, "vectors", "ids.jsonl"))
    parser.add_argument("--state", default=os.path.join(config.DATA_DIR, "vectors", "embed_state.json"))
    parser.add_argument(
        "--base-url",
        default=os.environ.get("MC_RAG_EMBED_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("MC_RAG_EMBED_KEY") or os.environ.get("DASHSCOPE_API_KEY", ""),
    )
    parser.add_argument(
        "--model", default=os.environ.get("MC_RAG_EMBED_MODEL") or "text-embedding-v4"
    )
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--limit", type=int, default=0, help="只扫前 N 行（调试用）")
    parser.add_argument("--doc-type", default="", help="只看某个 doc_type")
    args = parser.parse_args()

    with open(args.state, encoding="utf-8") as fh:
        state = json.load(fh)
    dim = int(state["dim"])
    rows = int(state["rows"])
    if args.limit:
        rows = min(rows, args.limit)

    client = EmbeddingClient(
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
        batch_size=1,
    )
    try:
        query_vector = client.embed([args.query])[0]
    except EmbeddingError as exc:
        print(f"查询向量失败：{exc}")
        return 1
    if len(query_vector) != dim:
        print(f"维度不一致：查询 {len(query_vector)}，索引 {dim}")
        return 1

    started = time.time()
    vectors = load_vectors(args.vectors, dim, rows)
    with open(args.ids, encoding="utf-8") as fh:
        ids = [json.loads(line) for line in fh][: len(vectors) // dim]

    scored: list[tuple[float, int]] = []
    for row in range(min(rows, len(ids))):
        offset = row * dim
        dot = 0.0
        for k in range(dim):
            dot += vectors[offset + k] * query_vector[k]
        if args.doc_type and ids[row].get("doc_type") != args.doc_type:
            continue
        scored.append((dot, row))
    scored.sort(reverse=True)

    elapsed = time.time() - started
    print(f"扫描 {len(scored)} 行，耗时 {elapsed:.2f}s\n")
    for score, row in scored[: args.top]:
        meta = ids[row]
        print(f"{score:.4f}  {meta['chunk_id']}  [{meta.get('doc_type','')}] {meta.get('title','')}")
        print(f"        {meta.get('heading_text','') or '(文档开头)'}")
        print(f"        {meta.get('url','')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
