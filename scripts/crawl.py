"""
    CLI 入口：scripts/crawl.py

    用法示例：
        # 默认用 sitemap 枚举正文条目，抓 30 条写入 data/output/documents.jsonl
        python scripts/crawl.py --limit 30

        # 只枚举不抓取，看看能拿到哪些标题
        python scripts/crawl.py --dry-run --limit 50

        # 按分类定向枚举（robots 禁止 ?pagefrom= 翻页，每个分类只有第一页）
        python scripts/crawl.py --source category --categories 方块,物品 --limit 20

        # 只处理给定标题文件（一行一个标题），适合补抓
        python scripts/crawl.py --pages titles.txt

        # 连教程命名空间一起抓
        python scripts/crawl.py --namespaces 0,9998 --limit 50

        # 抓英文站
        python scripts/crawl.py --base-url https://minecraft.wiki --lang en --limit 20
"""
import argparse
import os
import random
import re
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from acquire.enumerate import CategoryWalker, SitemapWalker
from acquire.html_cleaner import HtmlCleaner
from acquire.http import HttpClient
from acquire.pipeline import AcquirePipeline
from acquire.wiki import MinecraftWiki
from base.config import config
from base.logger import logger


def build_components(args):
    base_url = (args.base_url or config.BASE_URL).rstrip("/")
    cache_dir = config.RAW_DIR if (args.save_raw or config.SAVE_RAW) else None

    client = HttpClient(
        base_url=base_url,
        user_agent=config.USER_AGENT,
        delay=args.delay if args.delay is not None else config.REQUEST_DELAY,
        timeout=config.TIMEOUT,
        retries=config.RETRIES,
        respect_robots=config.RESPECT_ROBOTS,
        cache_dir=cache_dir,
        lang=config.LANG,
    )
    wiki = MinecraftWiki(client, base_url)
    cleaner = HtmlCleaner(
        drop_tags=config.DROP_TAGS,
        drop_classes=config.DROP_CLASSES,
        drop_ids=config.DROP_IDS,
        drop_table_classes=config.DROP_TABLE_CLASSES,
    )
    return client, wiki, cleaner


def read_title_file(path):
    # utf-8-sig：兼容 Windows 编辑器/PowerShell 带 BOM 的文件
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip().lstrip("\ufeff")
            if line and not line.startswith("#"):
                yield line


def parse_namespaces(args):
    if not args.namespaces:
        return config.ALLOW_NAMESPACES
    values = []
    for part in args.namespaces.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            values.append(int(part))
    return values or config.ALLOW_NAMESPACES


def collect_titles(args, wiki, namespaces):
    """产出待抓标题：标题文件 > sitemap > 分类 BFS。"""
    if args.pages:
        logger.info("从标题文件读取：%s", args.pages)
        return read_title_file(args.pages)

    if args.source == "sitemap":
        logger.info("枚举来源：sitemap（命名空间 %s）", ",".join(str(ns) for ns in namespaces))
        walker = SitemapWalker(wiki, namespaces=namespaces)
        if args.shuffle is not None:
            # sitemap 按标题字典序排列，取前 N 条会全是版本号页面；
            # 抽样时用固定种子打乱，保证可复现
            titles = list(walker.iter_titles(limit=None, skip_prefixes=config.SKIP_TITLE_PREFIXES))
            random.Random(args.shuffle).shuffle(titles)
            logger.info("已用种子 %s 打乱 %d 个标题", args.shuffle, len(titles))
            return iter(titles)
        return walker.iter_titles(limit=args.max_pages, skip_prefixes=config.SKIP_TITLE_PREFIXES)

    seeds = [s.strip() for s in (args.categories or "").split(",") if s.strip()]
    if not seeds:
        seeds = config.SEED_CATEGORIES
    logger.info("枚举来源：分类 BFS，种子：%s（深度 %d）", "、".join(seeds), args.depth)

    walker = CategoryWalker(
        wiki,
        max_depth=args.depth,
        max_categories=args.max_categories or config.MAX_CATEGORIES,
        skip_prefixes=config.SKIP_TITLE_PREFIXES,
    )
    return walker.walk(seeds, max_pages=args.max_pages or config.MAX_PAGES)


def filter_titles(titles, pattern):
    """按标题正则排除（例如去掉版本更新日志页）。"""
    if not pattern:
        return titles
    rx = re.compile(pattern)
    return (title for title in titles if not rx.search(title))


def apply_shard(titles, shard):
    """分片：shard 形如 "1/3"，只保留序号 i % 3 == 1 的标题（多进程并行时互补）。"""
    if not shard:
        return titles
    index, _, total = shard.partition("/")
    if not index.isdigit() or not total.isdigit() or int(total) < 1:
        raise ValueError(f"--shard 参数不合法：{shard!r}（应为 1/3 这种形式）")
    index, total = int(index), int(total)
    if not 0 <= index < total:
        raise ValueError(f"--shard 索引越界：{shard!r}")
    return (title for position, title in enumerate(titles) if position % total == index)


def main(argv=None):
    parser = argparse.ArgumentParser(description="MC_RAG 数据获取：Minecraft Wiki -> 清洗后的 JSONL")
    parser.add_argument("--source", choices=("sitemap", "category"), default="sitemap",
                        help="枚举来源：sitemap（默认，robots 允许且完整）或 category（按分类，仅第一页）")
    parser.add_argument("--categories", help="逗号分隔的种子分类（不带 Category: 前缀），仅 category 模式")
    parser.add_argument("--pages", help="标题列表文件，一行一个标题")
    parser.add_argument("--depth", type=int, default=config.MAX_DEPTH, help="子分类展开深度，默认取配置")
    parser.add_argument("--max-pages", type=int, help="枚举阶段最多取多少个标题")
    parser.add_argument("--max-categories", type=int, help="最多访问多少个分类")
    parser.add_argument("--limit", type=int, help="本次最多写入多少篇文档")
    parser.add_argument("--delay", type=float, help="请求间隔秒数，默认取配置")
    parser.add_argument("--out", default=config.OUTPUT_DIR, help="输出目录")
    parser.add_argument("--save-raw", action="store_true", help="把原始 HTML 缓存到 data/raw")
    parser.add_argument("--no-resume", action="store_true", help="忽略断点状态，重新抓")
    parser.add_argument("--dry-run", action="store_true", help="只枚举标题，不抓正文")
    parser.add_argument("--shuffle", type=int, nargs="?", const=0, default=None,
                        help="打乱 sitemap 标题顺序再取（可给种子，如 --shuffle 42），抽样用")
    parser.add_argument("--base-url", help="覆盖站点，如 https://minecraft.wiki")
    parser.add_argument("--lang", help="记录到 JSONL 的语种标记，默认取配置（抓英文站时传 en）")
    parser.add_argument("--namespaces", help="接受的命名空间，逗号分隔，如 0,9998（9998 = Tutorial）")
    parser.add_argument("--exclude-regex", help="标题匹配该正则就跳过，如 \"^Java版\\d|^基岩版\\d\" 去掉版本页")
    parser.add_argument("--shard", help="分片抓取，形如 1/3：只抓序号 i%%3==1 的标题，配合多进程并行")
    args = parser.parse_args(argv)

    _, wiki, cleaner = build_components(args)
    namespaces = parse_namespaces(args)

    if args.dry_run:
        titles = filter_titles(collect_titles(args, wiki, namespaces), args.exclude_regex)
        titles = apply_shard(titles, args.shard)
        count = 0
        for title in titles:
            count += 1
            print(f"{count:4d}. {title}")
            if args.limit and count >= args.limit:
                break
        logger.info("枚举到 %d 个标题（dry-run，未抓取正文）", count)
        return 0

    pipeline = AcquirePipeline(
        wiki=wiki,
        cleaner=cleaner,
        out_dir=args.out,
        site=wiki.base_url.replace("https://", "").replace("http://", ""),
        lang=args.lang or config.LANG,
        min_char=config.MIN_CHAR,
        resume=not args.no_resume,
        allow_namespaces=namespaces,
    )
    logger.info("输出目录：%s", args.out)

    titles = filter_titles(collect_titles(args, wiki, namespaces), args.exclude_regex)
    titles = apply_shard(titles, args.shard)
    try:
        stats = pipeline.run(titles, limit=args.limit)
    except KeyboardInterrupt:
        logger.warning("用户中断；状态已保存，可用相同命令续爬")
        return 130

    if stats["written"] == 0:
        logger.warning("没有写入任何文档，检查枚举来源/网络/清洗规则")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
