"""把 `vectors.f32` + `ids.jsonl` 导入 Milvus（走 REST，无 pymilvus）。

    # 真 Milvus（docker compose 起好后）
    python scripts/import_milvus.py --uri http://127.0.0.1:19530 --db mc_rag --recreate

    # 没有 Docker 时用假服务验证整条链路
    python scripts/mock_milvus.py --port 19530
    python scripts/import_milvus.py --uri http://127.0.0.1:19530 --limit 500

Milvus 里只放向量和轻量元数据（chunk_id / doc_id / doc_type / title / heading /
url / char_count），正文按 chunk_id 回 MySQL 查——这样集合小、加载快。
"""

from __future__ import annotations

import argparse
import array
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402
from store.milvus import MilvusError, MilvusStore  # noqa: E402

FIELDS = ("chunk_id", "doc_id", "doc_type", "title", "heading_text", "url", "char_count")


def load_ids(path: str) -> list[dict]:
    records: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description="导入向量到 Milvus")
    parser.add_argument("--vectors", default=os.path.join(config.DATA_DIR, "vectors", "vectors.f32"))
    parser.add_argument("--ids", default=os.path.join(config.DATA_DIR, "vectors", "ids.jsonl"))
    parser.add_argument("--uri", default=os.environ.get("MC_RAG_MILVUS_URI", "http://127.0.0.1:19530"))
    parser.add_argument("--db", default=os.environ.get("MC_RAG_MILVUS_DB", "mc_rag"))
    parser.add_argument("--collection", default="mc_chunks")
    parser.add_argument("--batch", type=int, default=200)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--recreate", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    logger = setup_logger()
    if not os.path.exists(args.vectors) or not os.path.exists(args.ids):
        logger.error("找不到向量文件 %s / %s，先跑 scripts/embed_chunks.py", args.vectors, args.ids)
        return 1

    ids = load_ids(args.ids)
    if not ids:
        logger.error("ids.jsonl 是空的")
        return 1
    dim = int(os.environ.get("MC_RAG_EMBED_DIM") or 0)
    state_path = os.path.join(os.path.dirname(args.vectors), "embed_state.json")
    if not dim and os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as fh:
            dim = int(json.load(fh).get("dim") or 0)
    if not dim:
        dim = 1024

    row_bytes = dim * 4
    total_rows = os.path.getsize(args.vectors) // row_bytes
    rows_wanted = min(len(ids), total_rows)
    if args.limit:
        rows_wanted = min(rows_wanted, args.offset + args.limit)
    logger.info(
        "向量文件：%d 行可用（%d 条 id），维度 %d，本次导入 %d 行",
        total_rows,
        len(ids),
        dim,
        max(0, rows_wanted - args.offset),
    )

    store = MilvusStore(args.uri, db_name=args.db)
    if args.dry_run:
        for index in range(args.offset, min(rows_wanted, args.offset + 3)):
            record = ids[index]
            print(
                json.dumps(
                    {"id": str(index), **{k: record.get(k) for k in FIELDS}, "dense_vector": f"<{dim} floats>"},
                    ensure_ascii=False,
                )
            )
        print("dry-run 结束，没有写入 Milvus。")
        return 0

    try:
        if args.recreate and store.has_collection(args.collection):
            logger.info("删除旧集合 %s", args.collection)
            store.drop_collection(args.collection)
        created = store.load_or_create(args.collection, dim=dim)
        logger.info("集合 %s %s", args.collection, "已新建" if created else "已存在，继续追加")
    except MilvusError as exc:
        logger.error("连接 Milvus 失败：%s", exc)
        return 1

    started = time.time()
    inserted = 0
    offset = args.offset
    with open(args.vectors, "rb") as fh:
        fh.seek(offset * row_bytes)
        while offset < rows_wanted:
            count = min(args.batch, rows_wanted - offset)
            raw = fh.read(count * row_bytes)
            if len(raw) < count * row_bytes:
                logger.warning("向量文件不完整，提前结束（读到 %d 字节）", len(raw))
                break
            floats = array.array("f")
            floats.frombytes(raw)
            batch = []
            for i in range(count):
                record = ids[offset + i]
                start = i * dim
                batch.append(
                    {
                        "id": str(offset + i),
                        "dense_vector": floats[start : start + dim].tolist(),
                        **{k: record.get(k) for k in FIELDS},
                    }
                )
            try:
                inserted += store.insert(args.collection, batch)
            except MilvusError as exc:
                logger.error("插入失败（offset=%d）：%s", offset, exc)
                return 1
            offset += count
            if inserted % 10000 < count:
                elapsed = time.time() - started
                logger.info(
                    "进度：%d / %d 行，%.0f 行/秒",
                    inserted,
                    rows_wanted - args.offset,
                    inserted / elapsed if elapsed else 0,
                )

    store.flush(args.collection)
    try:
        counted = store.count(args.collection)
    except MilvusError:
        counted = -1
    logger.info(
        "导入完成：写入 %d 行，集合内 %s 行，耗时 %.1f 秒",
        inserted,
        counted if counted >= 0 else "未知",
        time.time() - started,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
