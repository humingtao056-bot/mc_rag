"""对比"线程被借出多少"：同样是 40 路流式，线程版每次请求占一个线程直到答完，
ASGI 版只在构图那几毫秒借线程。

用法：python scripts/bench_threads_busy.py --asgi http://127.0.0.1:8094 --threaded http://127.0.0.1:8095 --n 40
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import statistics
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def ask(base: str, n: int) -> list[float]:
    lat: list[float] = []
    q = "你好呀，今天有点无聊"

    def one(i: int) -> None:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        body = json.dumps({"question": q, "session_id": f"tb-{int(time.time()*1000)}-{i}"}).encode()
        req = urllib.request.Request(base + "/api/stream", data=body,
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with opener.open(req, timeout=180) as resp:
                resp.read()
        except Exception:
            return
        lat.append(time.perf_counter() - t0)

    with ThreadPoolExecutor(max_workers=n) as pool:
        list(pool.map(one, range(n)))
    return lat


def sample(base: str, stop: threading.Event, out: dict) -> None:
    """线程版看进程线程数，ASGI 版看线程池 borrow。"""
    peak, samples = 0, []
    while not stop.is_set():
        try:
            if base.endswith(":8094"):
                url = base + "/api/asgi-stats"
                with urllib.request.urlopen(url, timeout=2) as r:
                    value = json.loads(r.read().decode())["threads"]["borrowed"]
            else:
                url = base + "/api/health"
                with urllib.request.urlopen(url, timeout=2) as r:
                    value = json.loads(r.read().decode())["threads"]
            samples.append(value)
            peak = max(peak, value)
        except Exception:
            pass
        time.sleep(0.05)
    out["peak"] = peak
    out["avg"] = round(statistics.mean(samples), 1) if samples else 0


def run(base: str, n: int) -> dict:
    out: dict = {}
    stop = threading.Event()
    watcher = threading.Thread(target=sample, args=(base, stop, out), daemon=True)
    watcher.start()
    t0 = time.perf_counter()
    lat = ask(base, n)
    wall = time.perf_counter() - t0
    stop.set()
    watcher.join(3)
    out.update({
        "ok": len(lat),
        "wall": round(wall, 2),
        "p50": round(statistics.median(lat), 2) if lat else 0,
    })
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--asgi", default="http://127.0.0.1:8094")
    ap.add_argument("--threaded", default="http://127.0.0.1:8095")
    ap.add_argument("--n", type=int, default=40)
    args = ap.parse_args()
    for label, base in (("线程版", args.threaded), ("ASGI", args.asgi)):
        info = run(base, args.n)
        unit = "线程数" if label == "线程版" else "借出线程"
        print(f"{label}: {info['ok']}/{args.n} 成功 · wall {info['wall']}s · 整段 p50 {info['p50']}s · "
              f"{unit} 平均 {info['avg']} / 峰值 {info['peak']}")
