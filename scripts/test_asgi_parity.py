"""ASGI 版与 threaded 版的行为对齐检查。

同一组请求分别打 8090（ThreadingHTTPServer）和 8091（uvicorn + 适配层），
比较状态码与 JSON 结构；会跳过的字段：时间、uptime、随机 id、模型原文。

用法：
    python scripts/test_asgi_parity.py            # 默认 8090 / 8091
    python scripts/test_asgi_parity.py --a http://127.0.0.1:8090 --b http://127.0.0.1:8091
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import sys
import urllib.error
import urllib.request
import uuid

VOLATILE = {
    "uptime_s", "elapsed_ms", "ms", "tokens", "session_id", "created_at", "updated_at",
    "recently", "answer", "reason", "text", "summary", "title", "url", "file", "bytes",
    "id", "post_id", "author_id", "user_id", "cookie", "new", "owner", "used", "auth_backend", "stats", "pending",
    # 进程内运行期指标：两个进程各自计数，天然不同
    "metrics", "memory_writer",
 }
SKIP_KEYS = VOLATILE


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method: str, path: str, payload: dict | None = None, timeout: int = 120):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
                return resp.status, _loads(body)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            return exc.code, _loads(body)


def _loads(text: str):
    try:
        return json.loads(text)
    except Exception:
        return text


def scrub(value, depth: int = 0):
    """把易变字段抹平，只留下"形状"。"""
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        return {k: ("…" if k in SKIP_KEYS else scrub(v, depth + 1)) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [scrub(v, depth + 1) for v in value[:2]] + (["…"] if len(value) > 2 else [])
    return value


def compare(name: str, a, b, failures: list[str]):
    sa, ba = a
    sb, bb = b
    ok_status = sa == sb
    ok_shape = scrub(ba) == scrub(bb)
    mark = "PASS" if ok_status and ok_shape else "FAIL"
    print(f"  {mark}  {name:<34} status {sa}/{sb}")
    if not ok_shape:
        print(f"        A: {json.dumps(scrub(ba), ensure_ascii=False)[:220]}")
        print(f"        B: {json.dumps(scrub(bb), ensure_ascii=False)[:220]}")
    if not ok_status:
        failures.append(f"{name}: status {sa} != {sb}")
    elif not ok_shape:
        failures.append(f"{name}: shape differs")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="http://127.0.0.1:8090")
    ap.add_argument("--b", default="http://127.0.0.1:8091")
    args = ap.parse_args()

    a, b = Client(args.a), Client(args.b)
    failures: list[str] = []
    print(f"A = {args.a}（threaded）  B = {args.b}（ASGI）")

    compare("GET /api/health", a.call("GET", "/api/health"), b.call("GET", "/api/health"), failures)
    compare("GET /api/notice", a.call("GET", "/api/notice"), b.call("GET", "/api/notice"), failures)
    compare("GET /api/ratelimit", a.call("GET", "/api/ratelimit"), b.call("GET", "/api/ratelimit"), failures)
    compare("GET /api/avatars", a.call("GET", "/api/avatars"), b.call("GET", "/api/avatars"), failures)
    compare("GET /api/forum/meta", a.call("GET", "/api/forum/meta"), b.call("GET", "/api/forum/meta"), failures)
    compare("GET /api/posts", a.call("GET", "/api/posts"), b.call("GET", "/api/posts"), failures)
    compare("GET /api/auth/me（匿名）", a.call("GET", "/api/auth/me"), b.call("GET", "/api/auth/me"), failures)

    compare("POST /api/logcheck（MC 日志）",
            a.call("POST", "/api/logcheck", {"text": "---- Minecraft Crash Report ----\nDescription: Initializing game\nnet.minecraft.ReportedException"}),
            b.call("POST", "/api/logcheck", {"text": "---- Minecraft Crash Report ----\nDescription: Initializing game\nnet.minecraft.ReportedException"}),
            failures)
    compare("POST /api/logcheck（Python 栈）",
            a.call("POST", "/api/logcheck", {"text": 'Traceback (most recent call last):\n  File "x.py", line 3\nValueError: boom'}),
            b.call("POST", "/api/logcheck", {"text": 'Traceback (most recent call last):\n  File "x.py", line 3\nValueError: boom'}),
            failures)
    compare("POST /api/sessions（新建）", a.call("POST", "/api/sessions", {"title": ""}),
            b.call("POST", "/api/sessions", {"title": ""}), failures)
    compare("GET /api/sessions", a.call("GET", "/api/sessions"), b.call("GET", "/api/sessions"), failures)
    compare("POST /api/auth/login（错密码）",
            a.call("POST", "/api/auth/login", {"username": "nobody", "password": "Bad@12345"}),
            b.call("POST", "/api/auth/login", {"username": "nobody", "password": "Bad@12345"}),
            failures)
    compare("POST /api/ask（空文本）", a.call("POST", "/api/ask", {"question": ""}),
            b.call("POST", "/api/ask", {"question": ""}), failures)
    # 会话 id 每个客户端各用各的：跨身份复用会被正确地判 403，不算差异
    sid_a = "parity-a-" + uuid.uuid4().hex[:8]
    sid_b = "parity-b-" + uuid.uuid4().hex[:8]
    compare("POST /api/ask（FQA）",
            a.call("POST", "/api/ask", {"question": "潮涌核心怎么激活", "session_id": sid_a}),
            b.call("POST", "/api/ask", {"question": "潮涌核心怎么激活", "session_id": sid_b}), failures)

    # SSE：只看事件类型序列，不看正文
    compare("POST /api/stream（事件类型）", _sse_types(a), _sse_types(b), failures)

    print()
    if failures:
        print(f"FAILED {len(failures)}:")
        for f in failures:
            print("  -", f)
        return 1
    print("全部一致（易变字段已抹平）")
    return 0


def _sse_types(client: Client):
    payload = json.dumps({"question": "红石中继器怎么调延迟",
                          "session_id": "parity-sse-" + uuid.uuid4().hex[:8]},
                         ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(client.base + "/api/stream", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    kinds: list[str] = []
    try:
        with client.opener.open(req, timeout=120) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:])
                except Exception:
                    continue
                kinds.append(event.get("type", "?"))
    except Exception as exc:  # pragma: no cover
        return 0, {"error": str(exc)}
    # delta 会出现几十次，压成一个
    compact = [k for i, k in enumerate(kinds) if k != "delta" or (i and kinds[i - 1] != "delta")]
    return 200, {"kinds": compact}


if __name__ == "__main__":
    sys.exit(main())



