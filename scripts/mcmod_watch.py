"""
    MC百科解封探测 + 自动续爬：scripts/mcmod_watch.py

    背景：2026-11-07 11:24 因 4 个并发抓取进程触发 mcmod.cn 防火墙，本机 IP 被封
    （站点返回 200 + 「你已被系统封禁」提示页，正文只有 373 字节）。封禁是临时的，
    但解除时间不确定，所以这里每 30 分钟用 1 个请求探一次，解封后立刻以单线程、
    1.5 秒间隔续爬（优先 class，再 post/modpack），避免再次触发。

    用法（后台运行）：
        python scripts/mcmod_watch.py --interval 1800 --delay 1.5
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acquire.http import HttpClient
from base.logger import logger

PROBE_URL = "https://www.mcmod.cn/class/2.html"
BAN_MARKERS = ("你已被系统封禁", "You have been banned")
SEED_DIRS = ("s0", "s1", "s2")
TARGET_DIR = "c0"


def is_banned(text):
    if len(text) < 2000:
        return True
    return any(marker in text for marker in BAN_MARKERS)


def probe(http):
    """返回 (是否仍被封, 说明)。"""
    try:
        response = http.get(PROBE_URL)
    except Exception as exc:  # 网络抖动不算解封
        return True, f"探测失败：{exc}"
    if is_banned(response.text):
        return True, f"仍被封禁（响应 {len(response.text)} 字节）"
    return False, f"已解封（响应 {len(response.text)} 字节）"


def merge_states():
    """把 s0/s1/s2 的断点合并到 c0，避免重复抓已经拿到的 671 条。"""
    merged = {"version": 1, "done": {}, "hashes": {}, "updated_at": ""}
    for name in SEED_DIRS:
        path = os.path.join("data", "output_mcmod", name, "_state.json")
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        merged["done"].update(data.get("done") or {})
        merged["hashes"].update(data.get("hashes") or {})
    if not merged["done"]:
        return 0

    target_dir = os.path.join("data", "output_mcmod", TARGET_DIR)
    os.makedirs(target_dir, exist_ok=True)
    merged["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(os.path.join(target_dir, "_state.json"), "w", encoding="utf-8") as handle:
        json.dump(merged, handle, ensure_ascii=False)
    return len(merged["done"])


def run_crawl(args, kind, out_dir, limit=None):
    command = [
        sys.executable, os.path.join("scripts", "crawl_mcmod.py"),
        "--kind", kind,
        "--sort-by-id",
        "--delay", str(args.delay),
        "--out", out_dir,
    ]
    if limit:
        command += ["--limit", str(limit)]
    logger.info("启动续爬：%s", " ".join(command))
    return subprocess.call(command)


def main():
    parser = argparse.ArgumentParser(description="探测 MC百科解封并自动续爬")
    parser.add_argument("--interval", type=float, default=1800, help="探测间隔秒数")
    parser.add_argument("--max-probes", type=int, default=48, help="最多探测多少次（48×30min=24h）")
    parser.add_argument("--delay", type=float, default=1.5, help="续爬时的请求间隔")
    parser.add_argument("--class-limit", type=int, default=3000,
                        help="模组页只抓按 id 排序的前 N 个（0 表示不限）")
    parser.add_argument("--dry-run", action="store_true", help="只探测一次")
    args = parser.parse_args()

    http = HttpClient(base_url="https://www.mcmod.cn", delay=1.0, timeout=30, retries=1, respect_robots=False)

    for attempt in range(1, args.max_probes + 1):
        banned, message = probe(http)
        logger.info("第 %d 次探测：%s", attempt, message)
        if not banned:
            seeded = merge_states()
            logger.info("已合并断点 %d 条到 data/output_mcmod/%s", seeded, TARGET_DIR)
            rc = run_crawl(args, "class", os.path.join("data", "output_mcmod", TARGET_DIR),
                           limit=args.class_limit or None)
            logger.info("class 抓取结束，退出码 %s", rc)
            rc = run_crawl(args, "post,modpack", os.path.join("data", "output_mcmod", "c1"))
            logger.info("post/modpack 抓取结束，退出码 %s", rc)
            return
        if args.dry_run:
            return
        time.sleep(args.interval)

    logger.warning("探测 %d 次仍未解封，放弃自动续爬", args.max_probes)


if __name__ == "__main__":
    main()
