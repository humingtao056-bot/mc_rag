"""把 FQA 问答对建成可查的索引：问题向量 + Milvus 集合。

产物：
    data/fqa_vectors.f32    每行 1024 个 float32（bge-m3）
    data/fqa_ids.jsonl      与向量同序，一行一条（fqa_id / question / answer / ...）
    Milvus 集合 mc_fqa      id + dense_vector + question/answer/doc_id/chunk_id/title/url/doc_type

用法：
    python scripts/build_fqa.py --fqa data/fqa.jsonl --embed-base-url http://127.0.0.1:8100/v1
    python scripts/build_fqa.py --limit 200 --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402
from embed.client import EmbeddingClient  # noqa: E402
from store.milvus import MilvusStore  # noqa: E402

logger = setup_logger(logger_file=os.path.join(config.LOG_DIR, "build_fqa.log"))

COLLECTION = "mc_fqa"


def load_rows(path: str, limit: int, min_answer: int) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if len(row.get("answer", "")) < min_answer:
                continue
            rows.append(row)
            if limit and len(rows) >= limit:
                break
    return rows


def embed_rows(client: EmbeddingClient, rows: list[dict], batch: int) -> list[list[float]]:
    vectors: list[list[float]] = []
    started = time.time()
    for start in range(0, len(rows), batch):
        chunk = rows[start:start + batch]
        texts = [row["question"] for row in chunk]
        vectors.extend(client.embed(texts))
        done = len(vectors)
        if done % (batch * 10) == 0 or done == len(rows):
            rate = done / max(time.time() - started, 1e-6)
            logger.info("向量化：%d/%d（%.0f 条/秒）", done, len(rows), rate)
    return vectors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 FQA 索引")
    parser.add_argument("--fqa", default=os.path.join(PROJECT_ROOT, "data", "fqa.jsonl"))
    parser.add_argument("--out-dir", default=os.path.join(PROJECT_ROOT, "data"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--min-answer", type=int, default=12)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--embed-base-url", default="http://127.0.0.1:8100/v1")
    parser.add_argument("--embed-model", default="bge-m3")
    parser.add_argument("--embed-key", default="local")
    parser.add_argument("--milvus-uri", default="http://127.0.0.1:19530")
    parser.add_argument("--milvus-db", default="default")
    parser.add_argument("--collection", default=COLLECTION)
    parser.add_argument("--no-milvus", action="store_true", help="只落本地向量文件")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    rows = load_rows(args.fqa, args.limit, args.min_answer)
    if not rows:
        logger.error("没有可用问答对：%s", args.fqa)
        return 1
    logger.info("读到 %d 条问答（最短答案 %d 字）", len(rows), args.min_answer)
    if args.dry_run:
        for row in rows[:3]:
            logger.info("样例：%s -> %s", row["question"], row["answer"][:60])
        return 0

    embed = EmbeddingClient(base_url=args.embed_base_url, api_key=args.embed_key, model=args.embed_model)
    dim = embed.probe()
    logger.info("嵌入维度：%d", dim)

    started = time.time()
    vectors = embed_rows(embed, rows, args.batch)
    import array as _array

    vectors_path = os.path.join(args.out_dir, "fqa_vectors.f32")
    ids_path = os.path.join(args.out_dir, "fqa_ids.jsonl")
    flat = _array.array("f", [value for vec in vectors for value in vec])
    with open(vectors_path, "wb") as fh:
        flat.tofile(fh)
    with open(ids_path, "w", encoding="utf-8") as fh:
        for index, row in enumerate(rows):
            meta = {
                "row": index,
                "fqa_id": row.get("fqa_id", ""),
                "question": row.get("question", ""),
                "answer": row.get("answer", ""),
                "doc_id": row.get("doc_id", ""),
                "chunk_id": row.get("chunk_id", ""),
                "doc_type": row.get("doc_type", ""),
                "title": row.get("title", ""),
                "url": row.get("url", ""),
                "char_count": len(row.get("answer", "")),
            }
            fh.write(json.dumps(meta, ensure_ascii=False) + "\n")
    logger.info("本地文件：%s（%.1f MB）、%s", vectors_path,
                os.path.getsize(vectors_path) / 1e6, ids_path)

    if args.no_milvus:
        logger.info("跳过 Milvus 导入（--no-milvus）")
        return 0

    store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
    if store.has_collection(args.collection):
        logger.info("集合 %s 已存在，删除重建", args.collection)
        store.drop_collection(args.collection)
    store.create_collection(args.collection, dim=dim, metric="IP", extra_fields=[
        {"fieldName": "fqa_id", "dataType": "VarChar", "elementTypeParams": {"max_length": "191"}},
        {"fieldName": "question", "dataType": "VarChar", "elementTypeParams": {"max_length": "1024"}},
        {"fieldName": "answer", "dataType": "VarChar", "elementTypeParams": {"max_length": "4096"}},
        {"fieldName": "doc_id", "dataType": "VarChar", "elementTypeParams": {"max_length": "191"}},
        {"fieldName": "chunk_id", "dataType": "VarChar", "elementTypeParams": {"max_length": "191"}},
        {"fieldName": "doc_type", "dataType": "VarChar", "elementTypeParams": {"max_length": "32"}},
        {"fieldName": "title", "dataType": "VarChar", "elementTypeParams": {"max_length": "1024"}},
        {"fieldName": "url", "dataType": "VarChar", "elementTypeParams": {"max_length": "2048"}},
        {"fieldName": "char_count", "dataType": "Int64"},
    ])
    store.load_collection(args.collection)

    milvus_rows = []
    for index, (row, vec) in enumerate(zip(rows, vectors)):
        milvus_rows.append({
            "id": str(index),
            "dense_vector": vec,
            "fqa_id": str(row.get("fqa_id", ""))[:191],
            "question": str(row.get("question", ""))[:1024],
            "answer": str(row.get("answer", ""))[:4096],
            "doc_id": str(row.get("doc_id", ""))[:191],
            "chunk_id": str(row.get("chunk_id", ""))[:191],
            "doc_type": str(row.get("doc_type", ""))[:32],
            "title": str(row.get("title", ""))[:1024],
            "url": str(row.get("url", ""))[:2048],
            "char_count": len(row.get("answer", "")),
        })

    written = 0
    for start in range(0, len(milvus_rows), 500):
        part = milvus_rows[start:start + 500]
        store.insert(args.collection, part)
        written += len(part)
        logger.info("写入 Milvus：%d/%d", written, len(milvus_rows))
    store.flush(args.collection)
    logger.info("导入完成：%d 行，耗时 %.1f 秒", written, time.time() - started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
