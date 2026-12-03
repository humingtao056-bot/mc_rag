"""把 data/dataset.jsonl 切成 chunk，产出 data/chunks.jsonl。

用法::

    python scripts/chunk_dataset.py                        # 全量切分
    python scripts/chunk_dataset.py --limit 50 --sample     # 抽样看看效果
    python scripts/chunk_dataset.py --max-chars 500 --overlap 60

输出的每一行是一个 chunk：

.. code-block:: json

    {
      "chunk_id": "mcwiki:方块::0003",
      "doc_id": "mcwiki:方块",
      "doc_type": "wiki",
      "title": "方块",
      "site": "zh.minecraft.wiki",
      "lang": "zh",
      "url": "https://zh.minecraft.wiki/w/方块",
      "heading_path": ["行为", "自然生成"],
      "heading_text": "行为 > 自然生成",
      "text": "自然生成\\n……",
      "char_count": 612,
      "chunk_index": 3,
      "doc_chars": 33591,
      "content_sha256": "…"
    }
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402
from chunk.splitter import split_text  # noqa: E402


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def percentile(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[index]


def build_chunks(doc: dict, args) -> list[dict]:
    text = doc.get("text") or ""
    if not text.strip():
        return []
    pieces = split_text(
        text,
        max_chars=args.max_chars,
        min_chars=args.min_chars,
        overlap=args.overlap,
    )
    records: list[dict] = []
    for index, piece in enumerate(pieces):
        body = piece.text.strip()
        if len(body) < max(args.min_doc_chars, 20):
            continue
        records.append(
            {
                "chunk_id": f"{doc['doc_id']}::{index:04d}",
                "doc_id": doc["doc_id"],
                "doc_type": doc.get("doc_type", ""),
                "title": doc.get("title", ""),
                "site": doc.get("site", ""),
                "lang": doc.get("lang", ""),
                "url": doc.get("url", ""),
                "heading_path": list(piece.heading_path),
                "heading_text": " > ".join(piece.heading_path),
                "text": body,
                "char_count": len(body),
                "chunk_index": index,
                "doc_chars": len(text),
                "content_sha256": sha256(body),
            }
        )
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description="把 dataset.jsonl 切成 chunk")
    parser.add_argument("--input", default=os.path.join(config.DATA_DIR, "dataset.jsonl"))
    parser.add_argument("--out", default=os.path.join(config.DATA_DIR, "chunks.jsonl"))
    parser.add_argument("--stats", default=os.path.join(config.DATA_DIR, "chunk_stats.json"))
    parser.add_argument("--max-chars", type=int, default=700, help="单块目标上限（字符）")
    parser.add_argument("--min-chars", type=int, default=120, help="段尾过短则并回上一块")
    parser.add_argument("--overlap", type=int, default=80, help="相邻块重叠字符数")
    parser.add_argument("--min-doc-chars", type=int, default=0, help="丢弃短于该长度的 chunk")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 篇文档")
    parser.add_argument("--no-dedupe", action="store_true", help="保留正文完全相同的 chunk")
    parser.add_argument("--sample", type=int, default=3, help="打印几个样例（0 不打印）")
    parser.add_argument("--sample-chars", type=int, default=400)
    args = parser.parse_args()

    logger = setup_logger()
    if not os.path.exists(args.input):
        logger.error("找不到输入文件：%s", args.input)
        return 1

    started = time.time()
    per_type = Counter()
    chars_per_type = Counter()
    chunk_sizes: list[int] = []
    chunks_per_doc: list[int] = []
    seen_hashes: dict[str, str] = {}
    duplicates = 0
    docs = 0
    written = 0
    skipped_docs = 0
    samples: list[dict] = []

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.input, encoding="utf-8") as src, open(args.out, "w", encoding="utf-8") as dst:
        for line in src:
            line = line.strip()
            if not line:
                continue
            if args.limit and docs >= args.limit:
                break
            doc = json.loads(line)
            docs += 1
            records = build_chunks(doc, args)
            if not records:
                skipped_docs += 1
                continue
            chunks_per_doc.append(len(records))
            for record in records:
                if not args.no_dedupe:
                    digest = record["content_sha256"]
                    if digest in seen_hashes:
                        duplicates += 1
                        continue
                    seen_hashes[digest] = record["chunk_id"]
                dst.write(json.dumps(record, ensure_ascii=False) + "\n")
                written += 1
                per_type[record["doc_type"]] += 1
                chars_per_type[record["doc_type"]] += record["char_count"]
                chunk_sizes.append(record["char_count"])
                if args.sample and len(samples) < args.sample:
                    samples.append(record)
            if docs % 2000 == 0:
                logger.info("进度：已处理 %d 篇，已写 %d 块", docs, written)

    elapsed = time.time() - started
    total_chars = sum(chunk_sizes)
    stats = {
        "docs": docs,
        "docs_skipped": skipped_docs,
        "chunks": written,
        "duplicate_chunks": duplicates,
        "chars": total_chars,
        "avg_chars": round(total_chars / written, 1) if written else 0,
        "p50": percentile(chunk_sizes, 0.5),
        "p90": percentile(chunk_sizes, 0.9),
        "max_chars": max(chunk_sizes) if chunk_sizes else 0,
        "min_chars": min(chunk_sizes) if chunk_sizes else 0,
        "chunks_per_doc_avg": round(sum(chunks_per_doc) / len(chunks_per_doc), 1) if chunks_per_doc else 0,
        "chunks_per_doc_max": max(chunks_per_doc) if chunks_per_doc else 0,
        "per_type": {
            key: {"chunks": per_type[key], "chars": chars_per_type[key]} for key in sorted(per_type)
        },
        "params": {
            "max_chars": args.max_chars,
            "min_chars": args.min_chars,
            "overlap": args.overlap,
            "min_doc_chars": args.min_doc_chars,
            "dedupe": not args.no_dedupe,
        },
        "elapsed_sec": round(elapsed, 1),
    }
    with open(args.stats, "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=2)

    logger.info("切分完成：%d 篇文档 → %d 块，共 %d 字", docs, written, total_chars)
    logger.info(
        "块长度：平均 %.0f，中位 %d，P90 %d，最大 %d；重复块丢弃 %d",
        stats["avg_chars"],
        stats["p50"],
        stats["p90"],
        stats["max_chars"],
        duplicates,
    )
    for key, value in stats["per_type"].items():
        logger.info("  %-14s %6d 块  %10d 字", key, value["chunks"], value["chars"])
    logger.info("输出：%s（%.1f MB）", args.out, os.path.getsize(args.out) / 1024 / 1024)

    for record in samples:
        print("=" * 70)
        print(f"{record['chunk_id']}  [{record['doc_type']}] {record['title']}  {record['char_count']} 字")
        print(f"路径：{record['heading_text'] or '(文档开头)'}")
        print("-" * 70)
        print(record["text"][: args.sample_chars])
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
