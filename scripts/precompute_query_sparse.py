"""离线预计算查询的 bge-m3 稀疏权重（评测用）。

为什么不在评测里直连服务：8 GB 显存上已经跑着 embedding/重排/意图三个服务，第二份
bge-m3 上 GPU 会 OOM；CPU 那份单进程 2.2 GB，和评测进程抢内存也不稳。评测只需要
64 条问题的权重，一次性算完落盘最省事（生产侧走 `scripts/serve_local_sparse.py`）。

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py scripts\\precompute_query_sparse.py --queries data\\eval_queries.jsonl --out data\\query_sparse.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from embed_sparse import SparseEncoder  # noqa: E402

DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "models", "bge-m3")


def main() -> int:
    parser = argparse.ArgumentParser(description="预计算查询的稀疏权重")
    parser.add_argument("--queries", default=os.path.join("data", "eval_queries.jsonl"))
    parser.add_argument("--out", default=os.path.join("data", "query_sparse.json"))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--max-len", type=int, default=384)
    parser.add_argument("--min-weight", type=float, default=0.001)
    parser.add_argument("--max-tokens", type=int, default=128)
    args = parser.parse_args()

    queries: list[str] = []
    with open(args.queries, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            queries.append(json.loads(line)["query"])
    print(f"待编码 {len(queries)} 条查询", flush=True)

    encoder = SparseEncoder(args.model, device=args.device, max_len=args.max_len)
    started = time.time()
    rows = encoder.encode(queries, min_weight=args.min_weight, max_tokens=args.max_tokens)
    elapsed = time.time() - started

    payload = {
        "model": os.path.basename(args.model),
        "device": args.device,
        "elapsed_ms": int(elapsed * 1000),
        "queries": {q: {str(k): round(v, 5) for k, v in row.items()} for q, row in zip(queries, rows)},
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    avg = sum(len(r) for r in rows) / max(len(rows), 1)
    print(f"完成：{len(rows)} 条，平均 {avg:.1f} 个 token，耗时 {elapsed:.1f}s，写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
