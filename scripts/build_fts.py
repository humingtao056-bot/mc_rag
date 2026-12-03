"""用 SQLite FTS5（trigram 分词）给 chunks.jsonl 建一个词法索引。

为什么用它：本机装不了 numpy/jieba，但 **sqlite3 是标准库**，且 SQLite 3.53
自带 FTS5 与 trigram 分词器。trigram 对中文很合适——不需要分词，"红石中继器"
会被拆成「红石中 / 石中继 / 中继器」这类三字窗口，查询时同样切窗口再 OR 起来。

产物 `data/fts.sqlite3` 是磁盘文件，查询时内存占用很小，适合小主机
（没有向量库时它可以独立作为检索后端，也可以和向量检索做混合）。

用法::

    python scripts/build_fts.py                 # 全量建库（约 1–2 分钟）
    python scripts/build_fts.py --limit 5000    # 先建个小库试
    python scripts/build_fts.py --rebuild       # 删掉旧库重建
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
  chunk_id     TEXT PRIMARY KEY,
  doc_id       TEXT NOT NULL,
  doc_type     TEXT NOT NULL DEFAULT '',
  title        TEXT NOT NULL DEFAULT '',
  heading_text TEXT NOT NULL DEFAULT '',
  url          TEXT NOT NULL DEFAULT '',
  char_count   INTEGER NOT NULL DEFAULT 0,
  chunk_index  INTEGER NOT NULL DEFAULT 0,
  text         TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  title,
  heading_text,
  text,
  content='chunks',
  content_rowid='rowid',
  tokenize='trigram'
);

-- 标题命中后要按 doc_id 回捞前两块；没有这个索引每篇都是一次全表扫（实测 3 篇 ~150 ms）
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id, chunk_index);

CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, title, heading_text, text)
  VALUES (new.rowid, new.title, new.heading_text, new.text);
END;

CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, title, heading_text, text)
  VALUES ('delete', old.rowid, old.title, old.heading_text, old.text);
END;
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="建 SQLite FTS5 词法索引")
    parser.add_argument("--input", default=os.path.join(config.DATA_DIR, "chunks.jsonl"))
    parser.add_argument("--db", default=os.path.join(config.DATA_DIR, "fts.sqlite3"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--batch", type=int, default=1000)
    args = parser.parse_args()

    logger = setup_logger()
    if args.rebuild and os.path.exists(args.db):
        logger.info("删除旧库 %s（%.1f MB）", args.db, os.path.getsize(args.db) / 1024 / 1024)
        os.remove(args.db)
    for suffix in ("-wal", "-shm"):
        path = args.db + suffix
        if args.rebuild and os.path.exists(path):
            os.remove(path)

    import sqlite3

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA cache_size=-200000")  # 约 200 MB 页缓存
    conn.executescript(SCHEMA)
    conn.commit()
    existing = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    if existing:
        logger.info("索引里已有 %d 条，继续追加（重复 chunk_id 会被忽略）", existing)

    started = time.time()
    inserted = 0
    skipped = 0
    read = 0
    batch: list[tuple] = []

    def count_rows() -> int:
        return conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]

    def flush() -> None:
        nonlocal inserted, skipped
        if not batch:
            return
        before = count_rows()
        conn.executemany(
            "INSERT OR IGNORE INTO chunks (chunk_id, doc_id, doc_type, title, heading_text, url, char_count, text)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            batch,
        )
        conn.commit()
        added = count_rows() - before
        inserted += added
        skipped += len(batch) - added
        batch.clear()

    with open(args.input, encoding="utf-8") as fh:
        for line in fh:
            if args.limit and read >= args.limit:
                break
            record = json.loads(line)
            read += 1
            batch.append(
                (
                    record["chunk_id"],
                    record["doc_id"],
                    record.get("doc_type", ""),
                    record.get("title", ""),
                    record.get("heading_text", ""),
                    record.get("url", ""),
                    int(record.get("char_count", 0)),
                    record.get("text", ""),
                )
            )
            if len(batch) >= args.batch:
                flush()
                if inserted and inserted % 20000 == 0:
                    logger.info("已写入 %d 条（%.1f 秒）", inserted, time.time() - started)
        flush()

    total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
    conn.commit()
    conn.close()

    size_mb = os.path.getsize(args.db) / 1024 / 1024
    logger.info(
        "建库完成：本次写入 %d 条、跳过重复 %d 条，库内共 %d 条；%s 共 %.1f MB，耗时 %.1f 秒",
        inserted,
        skipped,
        total,
        os.path.basename(args.db),
        size_mb,
        time.time() - started,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
