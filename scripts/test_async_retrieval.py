"""异步检索与同步检索的一致性测试：同一批问题，doc_id 列表必须一样。

用法：
    python scripts/test_async_retrieval.py            # 默认跑评测集里的 64 条
    python scripts/test_async_retrieval.py --limit 10
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.async_retrieval import AsyncRetrievalOptions, retrieve, retrieve_sync  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
QUERIES = ROOT / "data" / "eval_queries.jsonl"


def load_questions(limit: int) -> list[str]:
    rows: list[str] = []
    with QUERIES.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            rows.append(row.get("query") or row.get("question") or "")
            if limit and len(rows) >= limit:
                break
    return rows


async def run(limit: int) -> int:
    questions = load_questions(limit)
    options = AsyncRetrievalOptions()
    print(f"问题数 {len(questions)} · 集合 {options.collection} · top {options.top}")

    # 预热：第一次会加载 FTS 标题索引 + 建连接池，别把它算进对比里
    await retrieve(questions[0], options)
    retrieve_sync(questions[0], options)

    same = same_top1 = same_top3 = diff = 0
    async_ms: list[float] = []
    sync_ms: list[float] = []
    for index, question in enumerate(questions, 1):
        started = time.perf_counter()
        async_hits = await retrieve(question, options)
        async_ms.append((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        sync_hits = retrieve_sync(question, options)
        sync_ms.append((time.perf_counter() - started) * 1000)

        a = [h.get("doc_id") for h in async_hits]
        b = [h.get("doc_id") for h in sync_hits]
        if a and b and a[0] == b[0]:
            same_top1 += 1
        if a[:3] == b[:3]:
            same_top3 += 1
        if a == b:
            same += 1
        else:
            diff += 1
            if diff <= 5:
                print(f"  差异 #{index} {question[:24]}")
                print(f"    异步 {a}")
                print(f"    同步 {b}")

    def stats(values: list[float]) -> str:
        ordered = sorted(values)
        p50 = ordered[len(ordered) // 2]
        p95 = ordered[int(len(ordered) * 0.95) - 1] if len(ordered) > 1 else ordered[0]
        return f"p50 {p50:.1f} ms · p95 {p95:.1f} ms · 平均 {sum(values) / len(values):.1f} ms"

    print(f"Top-1 一致 {same_top1}/{len(questions)} · Top-3 一致 {same_top3}/{len(questions)}"
          f" · 整串一致 {same}/{len(questions)}")
    print(f"异步：{stats(async_ms)}")
    print(f"同步：{stats(sync_ms)}")
    return 0 if same_top3 == len(questions) else 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    return asyncio.run(run(args.limit))


if __name__ == "__main__":
    raise SystemExit(main())
