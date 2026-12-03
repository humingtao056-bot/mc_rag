"""
    抓取 Modrinth 项目介绍：scripts/crawl_modrinth.py

    补 Minecraft Wiki 没有的内容：光影包（shader）、资源包（resourcepack）、整合包（modpack）。
    数据来自 Modrinth 公开 API 的项目详情 body（Markdown），不是网页抓取，robots 无关。

    用法：
        python scripts/crawl_modrinth.py --type shader --limit 20 --delay 0.3 --out data\\output_modrinth
        python scripts/crawl_modrinth.py --type shader --limit 999999 --delay 0.3
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acquire.http import HttpClient
from base.logger import logger
from acquire.modrinth import MarkdownCleaner, ModrinthSite, PROJECT_TYPES
from acquire.pipeline import AcquirePipeline


def build_components(args):
    http = HttpClient(
        base_url="https://api.modrinth.com",
        user_agent=args.user_agent,
        delay=args.delay,
        timeout=args.timeout,
        retries=args.retries,
        respect_robots=False,  # 公开 JSON API，不涉及 robots
    )
    site = ModrinthSite(http)
    cleaner = MarkdownCleaner()
    return http, site, cleaner


def main():
    parser = argparse.ArgumentParser(description="抓取 Modrinth 项目介绍（光影/资源包/整合包）")
    parser.add_argument("--type", default="shader", choices=sorted(PROJECT_TYPES),
                        help="项目类型，默认 shader（光影）")
    parser.add_argument("--limit", type=int, default=0, help="最多抓多少个项目，0 表示不限")
    parser.add_argument("--offset", type=int, default=0, help="从搜索结果第几个开始")
    parser.add_argument("--delay", type=float, default=0.3, help="请求间隔秒数")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--min-char", type=int, default=120, help="低于该字数的正文丢弃")
    parser.add_argument("--out", default=os.path.join("data", "output_modrinth"))
    parser.add_argument("--no-resume", action="store_true", help="忽略断点，重头抓")
    parser.add_argument("--dry-run", action="store_true", help="只列标题，不抓正文")
    parser.add_argument("--user-agent", default="MC-RAG/0.1 (educational RAG data acquisition)")
    args = parser.parse_args()

    http, site, cleaner = build_components(args)
    limit = args.limit or None

    if args.dry_run:
        count = 0
        for key in site.iter_keys(args.type, limit=limit, offset=args.offset):
            print(key)
            count += 1
        logger.info("dry-run：%s 共 %d 个标识", args.type, count)
        return

    pipeline = AcquirePipeline(
        site, cleaner,
        out_dir=args.out,
        site="modrinth",
        lang="en",
        min_char=args.min_char,
        resume=not args.no_resume,
        allow_namespaces=(),
        doc_prefix="modrinth",
        doc_type=args.type,
    )
    keys = site.iter_keys(args.type, limit=limit, offset=args.offset)
    pipeline.run(keys, limit=limit)


if __name__ == "__main__":
    main()
