"""
    MC百科抓取入口：scripts/crawl_mcmod.py

    用法示例：
        # 先看要抓什么（不落盘）
        python scripts/crawl_mcmod.py --kind class --limit 20 --dry-run

        # 抓 500 个模组页
        python scripts/crawl_mcmod.py --kind class --limit 500 --delay 0.4

        # 分片并行（3 个进程各抓 1/3，写到不同目录，最后 merge）
        python scripts/crawl_mcmod.py --kind class --shard 0/3 --out data/output_mcmod/s0

    页面清单来源：
        class / item / modpack -> https://www.mcmod.cn/sitemap.xml（index，含 sitemap1/sitemap2）
        post                    -> /post?page=N 列表页（教程不在 sitemap 里）
"""
import argparse
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acquire.http import HttpClient
from acquire.mcmod import (
    BASE_URL,
    KIND_LABELS,
    KINDS,
    BannedError,
    McmodCleaner,
    McmodSite,
    split_key,
)
from acquire.pipeline import AcquirePipeline
from base.config import config
from base.logger import logger

RE_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")
RE_SITEMAP_INDEX = re.compile(r"<loc>\s*([^<\s]+sitemap\d*\.xml)\s*</loc>", re.I)
RE_POST_ID = re.compile(r"/post/(\d+)\.html")
RE_POST_PAGE = re.compile(r"/post\?page=(\d+)")


def parse_kinds(value):
    kinds = [part.strip() for part in (value or "").split(",") if part.strip()]
    unknown = [kind for kind in kinds if kind not in KINDS]
    if unknown:
        raise SystemExit(f"未知的页面类型：{unknown}，可选 {list(KINDS)}")
    return kinds or ["class"]


def build_site(delay=None, out_dir=None, use_cache=True):
    cache_dir = os.path.join(config.PROJECT_ROOT, "data", "raw_cache") if use_cache else None
    http = HttpClient(
        base_url=BASE_URL,
        user_agent=config.USER_AGENT,
        delay=config.REQUEST_DELAY if delay is None else delay,
        timeout=config.TIMEOUT,
        retries=config.RETRIES,
        respect_robots=config.RESPECT_ROBOTS,
        cache_dir=cache_dir,
        lang=config.LANG,
    )
    return McmodSite(http, BASE_URL)


def load_sitemap_keys(site, kinds):
    """从 sitemap 索引里取出 class/item/modpack 的页面标识。"""
    index = site.http.get(f"{BASE_URL}/sitemap.xml").text
    sitemaps = RE_SITEMAP_INDEX.findall(index) or [f"{BASE_URL}/sitemap1.xml"]
    keys = []
    for sitemap_url in sitemaps:
        text = site.http.get(sitemap_url).text
        for loc in RE_LOC.findall(text):
            match = re.search(r"/(class|item|modpack)/(\d+)\.html", loc)
            if match and match.group(1) in kinds:
                keys.append(f"{match.group(1)}:{match.group(2)}")
    # sitemap 里同一页面只出现一次，但仍按顺序去重，防止多个 sitemap 重叠
    return list(dict.fromkeys(keys))


def load_post_keys(site, max_pages=None):
    """教程不在 sitemap 里，只能翻 /post?page=N 列表页。"""
    first = site.http.get(f"{BASE_URL}/post/").text
    pages = [int(n) for n in RE_POST_PAGE.findall(first)]
    last_page = max(pages) if pages else 1
    if max_pages:
        last_page = min(last_page, int(max_pages))
    logger.info("教程列表共 %d 页，逐页收集页面 ID", last_page)

    keys = []
    for page in range(1, last_page + 1):
        html = first if page == 1 else site.http.get(f"{BASE_URL}/post?page={page}").text
        for page_id in RE_POST_ID.findall(html):
            keys.append(f"post:{page_id}")
        if page % 20 == 0:
            logger.info("教程列表已翻 %d/%d 页，累计 %d 条", page, last_page, len(keys))
    return list(dict.fromkeys(keys))


def collect_keys(args, site):
    kinds = args.kind_list
    keys = []
    # 物品页不在 sitemap 里（sitemap 只给 /item/list/... 列表页），
    # 所以要先用 scripts/enumerate_mcmod_items.py 产出 ID 清单，再从这里读。
    if getattr(args, "ids_file", ""):
        kind = kinds[0] if len(kinds) == 1 else "item"
        with open(args.ids_file, encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip().lstrip("\ufeff")
                if not line:
                    continue
                keys.append(line if ":" in line else f"{kind}:{line}")
        logger.info("从 %s 读入 %d 个页面标识", args.ids_file, len(keys))
    else:
        sitemap_kinds = [kind for kind in kinds if kind not in ("post", "item")]
        if sitemap_kinds:
            keys.extend(load_sitemap_keys(site, set(sitemap_kinds)))
        if "post" in kinds:
            keys.extend(load_post_keys(site, args.max_post_pages))

    if args.sort_by_id:
        keys.sort(key=lambda key: (split_key(key)[0], split_key(key)[1]))
    if args.shuffle is not None:
        random.Random(args.shuffle).shuffle(keys)
    return keys


def apply_shard(keys, shard_spec):
    if not shard_spec:
        return keys
    match = re.match(r"^(\d+)/(\d+)$", shard_spec.strip())
    if not match:
        raise SystemExit("--shard 需要写成 0/3 这种形式")
    index, total = int(match.group(1)), int(match.group(2))
    if not 0 <= index < total:
        raise SystemExit(f"--shard 的序号必须小于总数：{shard_spec}")
    return [key for position, key in enumerate(keys) if position % total == index]


def build_parser():
    parser = argparse.ArgumentParser(description="MC百科（mcmod.cn）抓取 + 清洗")
    parser.add_argument("--kind", default="class", help="页面类型，逗号分隔：class,item,modpack,post")
    parser.add_argument("--limit", type=int, default=0, help="最多写入多少条（0 表示不限）")
    parser.add_argument("--delay", type=float, default=None, help="每次请求前的等待秒数")
    parser.add_argument("--out", default=os.path.join("data", "output_mcmod"), help="输出目录")
    parser.add_argument("--ids-file", default="", help="从文件读页面标识（物品页不在 sitemap 里，用它喂 ID 清单）")
    parser.add_argument("--shard", default="", help="分片，如 0/3")
    parser.add_argument("--shuffle", type=int, nargs="?", const=0, default=None,
                        help="打乱顺序再取，可给随机种子")
    parser.add_argument("--sort-by-id", action="store_true", help="按页面 ID 排序（便于分片续爬）")
    parser.add_argument("--max-post-pages", type=int, default=0, help="教程列表最多翻多少页")
    parser.add_argument("--min-char", type=int, default=120, help="正文少于这个字数就跳过")
    parser.add_argument("--no-resume", action="store_true", help="忽略断点状态，重新抓")
    parser.add_argument("--dry-run", action="store_true", help="只列出页面标识，不抓正文")
    parser.add_argument("--no-cache", action="store_true",
                        help="不读写 data/raw_cache（用于绕过缓存里的封禁页）")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.kind_list = parse_kinds(args.kind)

    site = build_site(delay=args.delay, use_cache=not args.no_cache)
    keys = apply_shard(collect_keys(args, site), args.shard)
    logger.info("待抓取：%d 条（类型 %s）", len(keys), ",".join(args.kind_list))

    if args.dry_run:
        for key in keys[:50]:
            print(key, site.page_url(key))
        if len(keys) > 50:
            print(f"... 共 {len(keys)} 条")
        return 0

    pipeline = AcquirePipeline(
        wiki=site,
        cleaner=McmodCleaner(),
        out_dir=args.out,
        site="www.mcmod.cn",
        lang="zh",
        min_char=args.min_char,
        resume=not args.no_resume,
        allow_namespaces=(),
        doc_prefix="mcmod",
        doc_type="mod",
    )
    try:
        pipeline.run(keys, limit=args.limit or None)
    except BannedError as exc:
        # 被封不是"这一页失败"，继续跑只会把剩下几千页全记成失败，而且还在敲门。
        logger.error("围封禁中止：%s", exc)
        logger.error("已写入的部分保留在 %s，等解封后用同样的命令续跑即可", args.out)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
