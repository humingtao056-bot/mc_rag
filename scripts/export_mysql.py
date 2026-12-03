"""把 dataset.jsonl / chunks.jsonl 导出成 MySQL 可直接执行的 SQL。

    python scripts/export_mysql.py            # 生成 data/mysql_seed.sql
    cmd /c "mysql -h127.0.0.1 -P3307 -uroot -p123456 mc_rag < data\\mysql_seed.sql"

为什么不用 pymysql：这台机器 pip 装不了任何第三方包（ACL 拒绝），所以走
"生成 SQL + 官方 mysql 客户端导入"这条路。文件按 200 行一条 INSERT 拼，导入
7 万多块大约 2–4 分钟。

表结构见 deploy/mysql_schema.sql（docker compose 首次启动会自动建库建表）。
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

ESCAPES = str.maketrans(
    {
        "\\": "\\\\",
        "'": "\\'",
        '"': '\\"',
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
        "\x00": "\\0",
        "\x1a": "\\Z",
    }
)


def sql_str(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    # 去掉 4 字节以外的控制字符，避免 mysql 客户端在 Windows 控制台炸掉
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return "'" + text.translate(ESCAPES) + "'"


def emit_rows(out, table: str, columns: list[str], rows: list[list], batch: int = 200) -> int:
    total = 0
    for start in range(0, len(rows), batch):
        chunk = rows[start : start + batch]
        values = ",\n".join("(" + ",".join(sql_str(v) for v in row) + ")" for row in chunk)
        out.write(f"INSERT INTO {table} ({', '.join(columns)}) VALUES\n{values};\n")
        total += len(chunk)
    return total


def export_documents(path: str, out, limit: int) -> int:
    columns = [
        "doc_id", "site", "lang", "doc_type", "title", "url", "revision_id", "article_id",
        "categories", "headings", "text", "char_count", "table_count", "fetched_at", "content_sha256",
    ]
    rows: list[list] = []
    written = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if limit and written + len(rows) >= limit:
                break
            record = json.loads(line)
            rows.append(
                [
                    record.get("doc_id"),
                    record.get("site"),
                    record.get("lang"),
                    record.get("doc_type"),
                    record.get("title"),
                    record.get("url"),
                    record.get("revision_id"),
                    record.get("article_id"),
                    json.dumps(record.get("categories") or [], ensure_ascii=False),
                    json.dumps(record.get("headings") or [], ensure_ascii=False),
                    record.get("text"),
                    record.get("char_count"),
                    record.get("table_count"),
                    record.get("fetched_at"),
                    record.get("content_sha256"),
                ]
            )
            if len(rows) >= 500:
                written += emit_rows(out, "documents", columns, rows)
                rows = []
    if rows:
        written += emit_rows(out, "documents", columns, rows)
    return written


def _clip(value, limit: int):
    """按字符截断（utf8mb4 下按码点安全），防止 VARCHAR 超长整批导入失败。"""
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[:limit]


def export_chunks(path: str, out, limit: int) -> int:
    columns = [
        "chunk_id", "doc_id", "doc_type", "title", "heading_path", "heading_text",
        "chunk_index", "char_count", "url", "text",
    ]
    rows: list[list] = []
    written = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if limit and written + len(rows) >= limit:
                break
            record = json.loads(line)
            rows.append(
                [
                    _clip(record.get("chunk_id"), 191),
                    _clip(record.get("doc_id"), 191),
                    _clip(record.get("doc_type"), 32),
                    _clip(record.get("title"), 480),
                    _clip(" > ".join(record.get("heading_path") or []), 900),
                    _clip(record.get("heading_text"), 900),
                    record.get("chunk_index"),
                    record.get("char_count"),
                    _clip(record.get("url"), 2000),
                    record.get("text"),
                ]
            )
            if len(rows) >= 500:
                written += emit_rows(out, "chunks", columns, rows)
                rows = []
    if rows:
        written += emit_rows(out, "chunks", columns, rows)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 MySQL 种子 SQL")
    parser.add_argument("--documents", default=os.path.join(config.DATA_DIR, "dataset.jsonl"))
    parser.add_argument("--chunks", default=os.path.join(config.DATA_DIR, "chunks.jsonl"))
    parser.add_argument("--out", default=os.path.join(config.DATA_DIR, "mysql_seed.sql"))
    parser.add_argument("--limit", type=int, default=0, help="每张表最多导出多少行（调试用）")
    parser.add_argument("--no-documents", action="store_true")
    parser.add_argument("--no-chunks", action="store_true")
    args = parser.parse_args()

    logger = setup_logger()
    started = time.time()
    with open(args.out, "w", encoding="utf-8", newline="\n") as out:
        out.write("SET NAMES utf8mb4;\nSET FOREIGN_KEY_CHECKS=0;\n")
        out.write("TRUNCATE TABLE chunks;\nTRUNCATE TABLE documents;\n")
        docs = 0 if args.no_documents else export_documents(args.documents, out, args.limit)
        chunks = 0 if args.no_chunks else export_chunks(args.chunks, out, args.limit)
        out.write("SET FOREIGN_KEY_CHECKS=1;\n")
    size = os.path.getsize(args.out) / 1024 / 1024
    logger.info(
        "导出完成：documents %d 行，chunks %d 行，%s（%.1f MB），耗时 %.1f 秒",
        docs,
        chunks,
        args.out,
        size,
        time.time() - started,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
