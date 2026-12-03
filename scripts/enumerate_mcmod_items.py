"""枚举 MC百科的物品页 ID。

物品页（``/item/<id>.html``）**不在 sitemap 里**——sitemap 只给了物品列表页
``/item/list/<模组>-<页>.html``（约 1.2 万个）。所以要先翻列表页，从里面的链接
把物品 ID 收集出来，再交给 ``crawl_mcmod.py --ids-file`` 抓正文。

用法::

    python scripts/enumerate_mcmod_items.py --shard 0/3 --out data/item_ids_0.txt
    python scripts/enumerate_mcmod_items.py --merge data/item_ids_*.txt --out data/item_ids.txt
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402

BASE_URL = "https://www.mcmod.cn"
RE_LOC = re.compile(r"<loc>([^<]+)</loc>")
RE_LIST = re.compile(r"/item/list/\d+-\d+\.html")
RE_ITEM = re.compile(r"/item/(\d+)\.html")


def build_http(delay: float | None = None):
    from acquire.http import HttpClient

    return HttpClient(
        BASE_URL,
        user_agent=config.USER_AGENT,
        delay=config.REQUEST_DELAY if delay is None else delay,
        timeout=config.TIMEOUT,
        retries=config.RETRIES,
        respect_robots=config.RESPECT_ROBOTS,
        cache_dir=None,
        lang="zh",
    )


def list_page_urls(http) -> list[str]:
    """从 sitemap 索引里拿到所有物品列表页。"""
    index = http.get(f"{BASE_URL}/sitemap.xml").text
    sitemaps = RE_LOC.findall(index)
    urls: list[str] = []
    for url in sitemaps:
        text = http.get(url).text
        urls.extend(loc for loc in RE_LOC.findall(text) if RE_LIST.search(loc))
    # 保持顺序去重，分片才稳定
    return list(dict.fromkeys(urls))


def apply_shard(items: list[str], spec: str) -> list[str]:
    index_str, total_str = spec.split("/")
    index, total = int(index_str), int(total_str)
    return [item for position, item in enumerate(items) if position % total == index]


def merge_files(paths: list[str], out: str) -> int:
    ids: dict[str, None] = {}
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    ids[line] = None
    Path(out).write_text("\n".join(ids) + "\n", encoding="utf-8")
    return len(ids)


def main() -> int:
    parser = argparse.ArgumentParser(description="枚举 MC百科物品页 ID")
    parser.add_argument("--shard", default="", help="分片，如 0/3")
    parser.add_argument("--delay", type=float, default=0.8)
    parser.add_argument("--out", default=config.DATA_DIR + "/item_ids.txt")
    parser.add_argument("--merge", nargs="*", default=None, help="只合并已有的分片文件")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少个列表页（调试用）")
    args = parser.parse_args()

    logger = setup_logger(logger_file=os.path.join(config.LOG_DIR, "enumerate_items.log"))

    if args.merge is not None:
        count = merge_files(args.merge, args.out)
        logger.info("合并完成：%d 个物品 ID → %s", count, args.out)
        return 0

    http = build_http(args.delay)
    urls = list_page_urls(http)
    logger.info("物品列表页共 %d 个", len(urls))
    if args.shard:
        urls = apply_shard(urls, args.shard)
        logger.info("分片 %s：%d 个列表页", args.shard, len(urls))
    if args.limit:
        urls = urls[: args.limit]

    seen: dict[str, None] = {}
    for position, url in enumerate(urls, 1):
        try:
            html = http.get(url).text
        except Exception as exc:  # noqa: BLE001 - 单页失败不该中断枚举
            logger.warning("列表页失败 %s：%s", url, exc)
            continue
        if "已被系统封禁" in html or "You have been banned" in html:
            raise SystemExit(f"IP 已被 MC百科防火墙封禁（{url}），枚举中止；稍后再试或换出口 IP")
        for item_id in RE_ITEM.findall(html):
            seen.setdefault(item_id, None)
        if position % 50 == 0:
            logger.info("进度：%d/%d 个列表页，累计 %d 个物品", position, len(urls), len(seen))

    Path(args.out).write_text("\n".join(seen) + "\n", encoding="utf-8")
    logger.info("枚举完成：%d 个列表页 → %d 个物品 ID → %s", len(urls), len(seen), args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
