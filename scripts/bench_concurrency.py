"""并发曲线：同一台机器上，线程版 8090 与 ASGI 版 8091 在固定延时假模型下的表现。

用法（先把假模型桩和两个服务端都起好）：

    python scripts/fake_llm.py --port 8199 --tokens 40 --delay 0.05
    # 两个服务端都指到桩子：LLM_BASE_URL=http://127.0.0.1:8199/v1
    python scripts/bench_concurrency.py --levels 5,10,20,40

每个并发档位测两件事：
- 客户端侧：整段耗时、首字节（TTFT）的 p50/p95、吞吐（请求/秒）
- 服务端侧：压测期间 `/api/health.threads` 的峰值与平均（线程模型差异就看这里）
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
import urllib.request
import uuid


def post_stream(base: str, question: str, session: str) -> tuple[float, float, int]:
    """返回 (首字节秒, 整段秒, 事件数)。"""
    body = json.dumps({"question": question, "session_id": session}).encode("utf-8")
    request = urllib.request.Request(base + "/api/stream", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
    started = time.perf_counter()
    first = 0.0
    events = 0
    with urllib.request.urlopen(request, timeout=300) as resp:
        for line in resp:
            if not line.startswith(b"data:"):
                continue
            events += 1
            if not first and b'"type": "delta"' in line or (not first and b'"type":"delta"' in line):
                first = time.perf_counter() - started
    return first or (time.perf_counter() - started), time.perf_counter() - started, events


def health_threads(base: str) -> int:
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=5) as resp:
            return int(json.loads(resp.read()).get("threads") or 0)
    except Exception:  # noqa: BLE001
        return 0


def run_level(base: str, level: int, tag: str) -> dict:
    results: list[tuple[float, float, int]] = []
    lock = threading.Lock()

    def one(index: int) -> None:
        # 会话 id 一定要唯一：同名会话属于"另一个匿名身份"时会被正确判 403（有归属校验）
        unique = uuid.uuid4().hex[:10]
        try:
            info = post_stream(base, f"红石中继器怎么调延迟（{tag}-{level}-{index}）",
                               f"bench-{tag}-{level}-{index}-{unique}")
        except Exception as exc:  # noqa: BLE001
            print("  请求失败:", exc)
            return
        with lock:
            results.append(info)

    samples: list[int] = []
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            samples.append(health_threads(base))
            time.sleep(0.1)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    workers = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(level)]
    started = time.perf_counter()
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    wall = time.perf_counter() - started
    stop.set()
    watcher.join(timeout=2)
    if not results:
        return {"level": level, "ok": 0}

    ttft = sorted(r[0] for r in results)
    total = sorted(r[1] for r in results)

    def pct(values: list[float], p: float) -> float:
        index = min(len(values) - 1, int(len(values) * p))
        return values[index]

    return {
        "level": level,
        "ok": len(results),
        "wall": round(wall, 2),
        "qps": round(len(results) / wall, 2),
        "ttft_p50": round(statistics.median(ttft), 2),
        "ttft_p95": round(pct(ttft, 0.95), 2),
        "total_p50": round(statistics.median(total), 2),
        "total_p95": round(pct(total, 0.95), 2),
        "threads_avg": round(sum(samples) / len(samples), 1) if samples else 0,
        "threads_peak": max(samples) if samples else 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threaded", default="http://127.0.0.1:8090")
    ap.add_argument("--asgi", default="http://127.0.0.1:8091")
    ap.add_argument("--levels", default="5,10,20,40")
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args()
    levels = [int(x) for x in args.levels.split(",") if x.strip()]

    # 预热：懒加载客户端、连接池、FTS 标题索引都在第一次请求里建
    for base in (args.threaded, args.asgi):
        try:
            post_stream(base, "红石中继器怎么调延迟（预热）", f"warm-{int(time.time())}")
        except Exception as exc:  # noqa: BLE001
            print(f"预热失败 {base}: {exc}")

    rows: list[dict] = []
    for _round in range(args.rounds):
        for level in levels:
            for tag, base in (("threaded", args.threaded), ("asgi", args.asgi)):
                row = run_level(base, level, tag)
                row["server"] = tag
                rows.append(row)
                print(f"  {tag:8s} 并发 {level:3d} → ok {row.get('ok', 0):3d} · "
                      f"wall {row.get('wall')}s · qps {row.get('qps')} · "
                      f"TTFT p50 {row.get('ttft_p50')}s / p95 {row.get('ttft_p95')}s · "
                      f"整段 p50 {row.get('total_p50')}s · "
                      f"threads 平均 {row.get('threads_avg')} / 峰值 {row.get('threads_peak')}",
                      flush=True)

    print("\n| 服务端 | 并发 | 成功 | wall(s) | qps | TTFT p50(s) | TTFT p95(s) | 整段 p50(s) | 线程平均 | 线程峰值 |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in rows:
        print(f"| {row['server']} | {row['level']} | {row.get('ok', 0)} | {row.get('wall')} | "
              f"{row.get('qps')} | {row.get('ttft_p50')} | {row.get('ttft_p95')} | "
              f"{row.get('total_p50')} | {row.get('threads_avg')} | {row.get('threads_peak')} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
