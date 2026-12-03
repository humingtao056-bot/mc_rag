"""验证并发上限：超过 MC_RAG_MAX_STREAMS 的流式请求应立刻 503，而不是排队。"""
import concurrent.futures as cf
import http.cookiejar
import json
import sys
import time
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8093"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 3


def one(i):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    body = json.dumps({"question": "潮涌核心怎么激活", "session_id": f"bp-{int(time.time()*1000)}-{i}"}).encode()
    req = urllib.request.Request(BASE + "/api/stream", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    try:
        with opener.open(req, timeout=60) as resp:
            status, text = resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, text = exc.code, exc.read().decode("utf-8", "replace")
    return status, round(time.perf_counter() - t0, 2), text[:90].replace("\n", " ")


with cf.ThreadPoolExecutor(max_workers=N) as pool:
    for status, cost, head in pool.map(one, range(N)):
        print(status, cost, "s", head)
