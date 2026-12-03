"""构建"父块"索引：把同一 (doc_id, heading_path) 下的子块拼回整节。

背景：检索命中 500 字左右的子块时，答案常常缺上下文（参考模板里叫"子块找父块"）。
父块 = 同一文档同一小节下的所有子块按 chunk_index 拼接，去掉子块开头重复的小节名。

产物：data/parents.sqlite3
  parents(parent_id PK, doc_id, doc_type, title, heading_path, url, text, char_count)
  chunk_parent(chunk_id PK, parent_id)

用法：
  python scripts/build_parents.py                     # 全量构建
  python scripts/build_parents.py --max-chars 3000    # 父块超长时按子块边界截断
  python scripts/build_parents.py --limit 5000        # 只处理前 N 个块（调试）
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections import OrderedDict

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from base.logger import setup_logger  # noqa: E402

logger = setup_logger()

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=OFF;

CREATE TABLE parents (
    parent_id   TEXT PRIMARY KEY,
    doc_id      TEXT NOT NULL,
    doc_type    TEXT,
    title       TEXT,
    heading_path TEXT,
    url         TEXT,
    text        TEXT,
    char_count  INTEGER
);

CREATE TABLE chunk_parent (
    chunk_id  TEXT PRIMARY KEY,
    parent_id TEXT NOT NULL
);

CREATE INDEX idx_parents_doc ON parents(doc_id);
"""


def parent_key(record: dict) -> str:
    """(doc_id, heading_path) → parent_id。"""
    path = record.get("heading_path") or []
    if isinstance(path, str):
        path = [path]
    suffix = " > ".join(path) if path else "(正文)"
    return f"{record['doc_id']}##{suffix}"


def strip_heading_line(text: str, heading_path) -> str:
    """子块首行往往是所属小节名（或最后一级小节名），拼接时去掉，避免重复。"""
    if not text or not heading_path:
        return text
    if isinstance(heading_path, str):
        heading_path = [heading_path]
    first, _, rest = text.partition("\n")
    wanted = {heading_path[-1], " > ".join(heading_path), heading_path[0]}
    return rest if first.strip() in wanted else text


def main() -> int:
    parser = argparse.ArgumentParser(description="构建父块索引（子块 → 整节）")
    parser.add_argument("--input", default=os.path.join(PROJECT_ROOT, "data", "chunks.jsonl"))
    parser.add_argument("--db", default=os.path.join(PROJECT_ROOT, "data", "parents.sqlite3"))
    parser.add_argument("--max-chars", type=int, default=3000, help="父块正文上限，超出按子块边界截断")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个块（0 表示全部）")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        logger.error("找不到输入文件：%s", args.input)
        return 1

    started = time.time()
    groups: "OrderedDict[str, dict]" = OrderedDict()
    mappings: list[tuple[str, str]] = []
    total = 0

    with open(args.input, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            total += 1
            key = parent_key(record)
            mappings.append((record["chunk_id"], key))
            group = groups.get(key)
            if group is None:
                group = {
                    "parent_id": key,
                    "doc_id": record["doc_id"],
                    "doc_type": record.get("doc_type", ""),
                    "title": record.get("title", ""),
                    "heading_path": " > ".join(record.get("heading_path") or []) or "(正文)",
                    "url": record.get("url", ""),
                    "parts": [],
                    "chars": 0,
                }
                groups[key] = group
            body = strip_heading_line(record.get("text", ""), record.get("heading_path"))
            if group["chars"] and group["chars"] + len(body) > args.max_chars:
                continue  # 父块已满，后续子块只登记映射
            group["parts"].append(body)
            group["chars"] += len(body)
            if args.limit and total >= args.limit:
                break

    logger.info("读取 %d 个块，聚合出 %d 个父块", total, len(groups))

    if os.path.exists(args.db):
        os.remove(args.db)
    conn = sqlite3.connect(args.db)
    try:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT OR REPLACE INTO parents(parent_id, doc_id, doc_type, title, heading_path, url, text, char_count)"
            " VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    g["parent_id"], g["doc_id"], g["doc_type"], g["title"],
                    g["heading_path"], g["url"], "\n".join(g["parts"]), sum(len(p) for p in g["parts"]),
                )
                for g in groups.values()
            ],
        )
        conn.commit()
        conn.executemany(
            "INSERT OR REPLACE INTO chunk_parent(chunk_id, parent_id) VALUES (?,?)", mappings
        )
        conn.commit()
        logger.info("子块映射：%d 条", len(mappings))
        logger.info("父块写入完成：%d 条 / %.1f MB", len(groups), os.path.getsize(args.db) / 1024 / 1024)
    finally:
        conn.close()

    char_counts = [sum(len(p) for p in g["parts"]) for g in groups.values()]
    char_counts.sort()
    n = len(char_counts) or 1
    logger.info(
        "父块字数：p50 %d / p90 %d / max %d / 平均 %d",
        char_counts[n // 2], char_counts[n * 9 // 10], char_counts[-1], sum(char_counts) // n,
    )
    logger.info("耗时 %.1f 秒", time.time() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())
