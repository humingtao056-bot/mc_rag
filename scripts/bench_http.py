"""两个 HTTP 服务器实现的并发对比：ThreadingHTTPServer(8090) vs uvicorn+ASGI(8091)。

跑两组：
  ask     —— 并发 N 个 /api/ask（问答库命中，单条约 0.15 s），看吞吐与尾延迟
  stream  —— 并发 M 个 /api/stream（SSE 整段读完，单条约 2.5 s），看流式互不阻塞

用法：
    python scripts/bench_http.py --n 16 --m 6
    python scripts/bench_http.py --a http://127.0.0.1:8090 --b http://127.0.0.1:8091 --n 32
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import json
import statistics
import time
import urllib.request
import uuid


def _post(base: str, path: str, payload: dict, timeout: float = 180) -> tuple[float, int]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
            return time.perf_counter() - start, resp.status
    except Exception as exc:  # pragma: no cover
        return time.perf_counter() - start, getattr(exc, "code", 0)


def _stream(base: str, question: str, timeout: float = 180) -> tuple[float, float, int]:
    payload = json.dumps({"question": question, "session_id": "bench-" + uuid.uuid4().hex[:8]},
                         ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + "/api/stream", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    start = time.perf_counter()
    first = 0.0
    status = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            for raw in resp:
                if raw.strip().startswith(b"data:") and not first:
                    first = time.perf_counter() - start
        return time.perf_counter() - start, first, status
    except Exception:  # pragma: no cover
        return time.perf_counter() - start, first or 0.0, status


def _stat(name: str, values: list[float], wall: float) -> str:
    if not values:
        return f"{name}: 无数据"
    ordered = sorted(values)
    p50 = statistics.median(ordered)
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    qps = len(values) / wall if wall > 0 else 0
    return (f"{name}: n={len(values)} wall={wall:.2f}s qps={qps:.1f} "
            f"p50={p50 * 1000:.0f}ms p95={p95 * 1000:.0f}ms max={ordered[-1] * 1000:.0f}ms")


def bench_ask(base: str, n: int, question: str) -> str:
    start = time.perf_counter()
    with futures.ThreadPoolExecutor(max_workers=n) as pool:
        results = list(pool.map(lambda _: _post(base, "/api/ask", {"question": question,
                                                                   "session_id": "bench-" + uuid.uuid4().hex[:8]}), range(n)))
    wall = time.perf_counter() - start
    ok = [lat for lat, status in results if status == 200]
    bad = [status for _, status in results if status != 200]
    line = _stat(f"ask×{n}", ok, wall)
    if bad:
        line += f" 失败={bad[:5]}"
    return line


def bench_stream(base: str, m: int, question: str) -> tuple[str, str]:
    start = time.perf_counter()
    with futures.ThreadPoolExecutor(max_workers=m) as pool:
        results = list(pool.map(lambda _: _stream(base, question), range(m)))
    wall = time.perf_counter() - start
    total = [r[0] for r in results if r[2] == 200]
    firsts = [r[1] for r in results if r[2] == 200 and r[1]]
    bad = [r[2] for r in results if r[2] != 200]
    line = _stat(f"stream×{m}（整段）", total, wall)
    if bad:
        line += f" 失败={bad[:5]}"
    first_line = _stat(f"stream×{m}（首字节）", firsts, wall)
    return line, first_line


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="http://127.0.0.1:8090", help="threaded 版")
    ap.add_argument("--b", default="http://127.0.0.1:8091", help="ASGI 版")
    ap.add_argument("--n", type=int, default=16, help="并发的问答数")
    ap.add_argument("--m", type=int, default=6, help="并发的 SSE 数")
    ap.add_argument("--question", default="潮涌核心怎么激活")
    ap.add_argument("--stream-question", default="红石中继器怎么调延迟")
    args = ap.parse_args()

    for name, base in (("threaded", args.a), ("ASGI", args.b)):
        print(f"== {name}  {base}")
        print("  " + bench_ask(base, args.n, args.question))
        whole, first = bench_stream(base, args.m, args.stream_question)
        print("  " + whole)
        print("  " + first)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
