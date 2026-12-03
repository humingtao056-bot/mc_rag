"""命令行检索（FTS5 词法）：先建库再查。

    python scripts/build_fts.py
    python scripts/search_fts.py "红石中继器怎么调延迟" --top 5
    python scripts/search_fts.py "光影怎么装" --doc-type shader
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from retrieve.fts import search  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="FTS5 检索")
    parser.add_argument("query")
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--doc-type", default="")
    parser.add_argument("--db", default=os.path.join(config.DATA_DIR, "fts.sqlite3"))
    parser.add_argument("--snippet", type=int, default=160)
    args = parser.parse_args()

    try:
        hits = search(args.query, limit=args.top, doc_type=args.doc_type or None, db_path=args.db)
    except FileNotFoundError as exc:
        print(exc)
        return 1

    if not hits:
        print("没有命中")
        return 0
    for index, hit in enumerate(hits, start=1):
        print(f"{index}. [{hit['doc_type']}] {hit['title']}  (score {hit['score']:.3f})")
        print(f"   {hit['chunk_id']}  {hit['heading_text']}  {hit['url']}")
        print(f"   {hit['snippet'][: args.snippet]}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
