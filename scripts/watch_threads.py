"""压测时观察 /api/health 里的 threads 峰值：线程版 vs 异步版。

用法：
    python scripts/watch_threads.py --base http://127.0.0.1:8090 --n 10
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.request


def health(base: str) -> dict:
    with urllib.request.urlopen(base + "/api/health", timeout=10) as resp:
        return json.loads(resp.read())


def one_stream(base: str, idx: int) -> None:
    body = json.dumps({"question": f"红石中继器怎么调延迟（第 {idx} 问）",
                       "session_id": f"watch-{idx}-{int(time.time() * 1000)}"}).encode()
    req = urllib.request.Request(base + "/api/stream", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            for _ in resp:
                pass
    except Exception as exc:  # noqa: BLE001
        print("  请求失败:", exc)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8091")
    ap.add_argument("--n", type=int, default=10)
    args = ap.parse_args()

    base_threads = health(args.base).get("threads", 0)
    samples: list[int] = []
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            try:
                samples.append(health(args.base).get("threads", 0))
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.15)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    started = time.perf_counter()
    workers = [threading.Thread(target=one_stream, args=(args.base, i), daemon=True)
               for i in range(args.n)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    stop.set()
    watcher.join(timeout=2)
    wall = time.perf_counter() - started
    after = health(args.base).get("threads", 0)
    peak = max(samples) if samples else base_threads
    avg = sum(samples) / len(samples) if samples else base_threads
    print(f"{args.base}  {args.n} 路 SSE 用时 {wall:.2f}s")
    print(f"  线程数：空闲 {base_threads} → 平均 {avg:.1f} / 峰值 {peak} → 结束 {after}"
          f"（采样 {len(samples)} 次）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
