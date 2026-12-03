"""把 vectors.f32 + ids.jsonl 导入 Qdrant。

点 id 用行号（0..N-1），payload 里带 chunk_id / doc_id / doc_type / title /
heading_text / url / 正文 text，检索命中后可直接返回原文，不必回查 MySQL。

用法::

    # 先看会写入什么（不连服务器）
    python scripts/import_qdrant.py --dry-run

    # 小主机上起了 Qdrant 后
    python scripts/import_qdrant.py --url http://192.168.1.10:6333 --collection mc_chunks --recreate

    # 只导前 1000 条试试
    python scripts/import_qdrant.py --limit 1000 --collection mc_chunks_test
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
from store.qdrant import QdrantError, QdrantStore  # noqa: E402


def load_texts(chunks_path: str) -> dict[str, dict]:
    """chunk_id → {text, lang}；只保留导入需要的字段。"""
    mapping: dict[str, dict] = {}
    if not os.path.exists(chunks_path):
        return mapping
    with open(chunks_path, encoding="utf-8") as fh:
        for line in fh:
            record = json.loads(line)
            mapping[record["chunk_id"]] = {"text": record.get("text", ""), "lang": record.get("lang", "")}
    return mapping


def main() -> int:
    parser = argparse.ArgumentParser(description="导入向量到 Qdrant")
    parser.add_argument("--vectors", default=os.path.join(config.DATA_DIR, "vectors", "vectors.f32"))
    parser.add_argument("--ids", default=os.path.join(config.DATA_DIR, "vectors", "ids.jsonl"))
    parser.add_argument("--state", default=os.path.join(config.DATA_DIR, "vectors", "embed_state.json"))
    parser.add_argument("--chunks", default=os.path.join(config.DATA_DIR, "chunks.jsonl"))
    parser.add_argument("--url", default=os.environ.get("MC_RAG_QDRANT_URL", "http://127.0.0.1:6333"))
    parser.add_argument("--api-key", default=os.environ.get("MC_RAG_QDRANT_KEY", ""))
    parser.add_argument("--collection", default="mc_chunks")
    parser.add_argument("--batch", type=int, default=128)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--recreate", action="store_true", help="先删掉同名集合再建")
    parser.add_argument("--no-quantize", action="store_true", help="关闭 int8 标量量化")
    parser.add_argument("--no-text", action="store_true", help="payload 不带正文（省空间，检索后回查）")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要写入的 payload")
    args = parser.parse_args()

    logger = setup_logger()
    for path in (args.vectors, args.ids, args.state):
        if not os.path.exists(path):
            logger.error("找不到 %s，先跑 scripts/embed_chunks.py", path)
            return 1

    with open(args.state, encoding="utf-8") as fh:
        state = json.load(fh)
    dim = int(state["dim"])
    rows = int(state["rows"])
    if args.limit:
        rows = min(rows, args.limit)

    expected_bytes = os.path.getsize(args.vectors)
    if expected_bytes < rows * dim * 4:
        logger.error("vectors.f32 只有 %d 字节，少于 %d 行 × %d 维所需的 %d 字节", expected_bytes, rows, dim, rows * dim * 4)
        return 1

    logger.info("准备导入：%d 行 × %d 维（模型 %s）", rows, dim, state.get("model"))
    texts = {} if args.no_text else load_texts(args.chunks)
    if not args.no_text and not texts:
        logger.warning("没有读到 chunks.jsonl，payload 里将不带正文")

    store = QdrantStore(url=args.url, api_key=args.api_key)
    if not args.dry_run:
        try:
            info = store.collection_info(args.collection)
        except QdrantError as exc:
            logger.error("连不上 Qdrant：%s", exc)
            return 1
        if info and args.recreate:
            logger.info("删除已有集合 %s", args.collection)
            store.delete_collection(args.collection)
            info = None
        if info:
            size = ((info.get("config") or {}).get("params") or {}).get("vectors", {}).get("size")
            if size and int(size) != dim:
                logger.error("集合维度 %s 与向量维度 %d 不一致，请加 --recreate", size, dim)
                return 1
            logger.info("集合已存在，追加写入（当前 %d 点）", store.count(args.collection))
        else:
            store.create_collection(
                args.collection, dim=dim, quantize=not args.no_quantize
            )
            store.create_payload_indexes(args.collection)
            logger.info("已创建集合 %s（%d 维，Cosine%s）", args.collection, dim, "，int8 量化" if not args.no_quantize else "")

    started = time.time()
    imported = 0
    batch: list[dict] = []
    printed = 0

    def flush() -> None:
        nonlocal imported
        if not batch:
            return
        if not args.dry_run:
            store.upsert(args.collection, batch)
        imported += len(batch)
        batch.clear()

    with open(args.vectors, "rb") as vec_fh, open(args.ids, encoding="utf-8") as id_fh:
        for row, line in enumerate(id_fh):
            if row >= rows:
                break
            meta = json.loads(line)
            raw = vec_fh.read(dim * 4)
            if len(raw) != dim * 4:
                logger.error("第 %d 行向量长度不对：%d 字节", row, len(raw))
                return 1
            vector = array.array("f")
            vector.frombytes(raw)
            payload = {
                "chunk_id": meta["chunk_id"],
                "doc_id": meta.get("doc_id", ""),
                "doc_type": meta.get("doc_type", ""),
                "title": meta.get("title", ""),
                "heading_text": meta.get("heading_text", ""),
                "url": meta.get("url", ""),
                "char_count": meta.get("char_count", 0),
            }
            extra = texts.get(meta["chunk_id"])
            if extra:
                payload["text"] = extra["text"]
                payload["lang"] = extra["lang"]
            point = {"id": row, "vector": vector.tolist(), "payload": payload}
            if args.dry_run and printed < 2:
                printed += 1
                print(json.dumps(point, ensure_ascii=False)[:1200])
                print("-" * 60)
            batch.append(point)
            if len(batch) >= args.batch:
                flush()
                if not args.dry_run and imported % 5000 == 0:
                    elapsed = time.time() - started
                    logger.info("进度：%d/%d（%.0f 点/秒）", imported, rows, imported / max(elapsed, 0.1))
        flush()

    elapsed = time.time() - started
    if args.dry_run:
        logger.info("dry-run：将写入 %d 个点，payload 约 %.1f MB", imported, imported * 0.0015)
        return 0
    logger.info("导入完成：%d 个点，耗时 %.1f 分钟", imported, elapsed / 60)
    logger.info("集合 %s 当前点数：%d", args.collection, store.count(args.collection))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
