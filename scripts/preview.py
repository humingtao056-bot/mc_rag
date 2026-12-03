"""
    单页预览：scripts/preview.py

    调试清洗规则用：抓一个条目，直接打印清洗结果，不写 JSONL。
        python scripts/preview.py 方块
        python scripts/preview.py 钻石 --head 3000 --save-raw
"""
import argparse
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from acquire.html_cleaner import HtmlCleaner
from acquire.http import HttpClient
from acquire.wiki import MinecraftWiki
from base.config import config


def main(argv=None):
    parser = argparse.ArgumentParser(description="抓取并预览单个条目的清洗结果")
    parser.add_argument("title", help="条目标题，如 方块")
    parser.add_argument("--head", type=int, default=2000, help="打印前多少个字符，0 表示全部")
    parser.add_argument("--save-raw", action="store_true", help="把原始 HTML 存到 data/raw")
    parser.add_argument("--base-url", default=config.BASE_URL)
    args = parser.parse_args(argv)

    cache_dir = config.RAW_DIR if args.save_raw else None
    client = HttpClient(args.base_url, user_agent=config.USER_AGENT, delay=config.REQUEST_DELAY,
                        timeout=config.TIMEOUT, retries=config.RETRIES,
                        respect_robots=config.RESPECT_ROBOTS, cache_dir=cache_dir)
    wiki = MinecraftWiki(client, args.base_url)
    page = wiki.fetch(args.title)

    cleaner = HtmlCleaner(
        drop_tags=config.DROP_TAGS, drop_classes=config.DROP_CLASSES,
        drop_ids=config.DROP_IDS, drop_table_classes=config.DROP_TABLE_CLASSES,
    )
    result = cleaner.clean(page.html, title=page.title)
    text = result["text"]

    print(f"标题      : {page.title}")
    print(f"URL       : {page.url}")
    print(f"revision  : {page.revision_id}")
    print(f"分类      : {', '.join(page.categories[:8])}")
    print(f"标题数    : {len(result['headings'])}")
    print(f"表格数    : {result['table_count']}")
    print(f"正文字数  : {len(text)}")
    print(f"标题列表  : {result['headings']}")
    print("-" * 60)
    print(text if not args.head else text[: args.head])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
