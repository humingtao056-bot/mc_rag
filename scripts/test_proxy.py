#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""经反向代理（HTTPS）验证：登录闸门、Secure Cookie、SSE 不被缓冲。

用法：
    python scripts/test_proxy.py                       # 默认 https://127.0.0.1:8443
    python scripts/test_proxy.py --base https://192.168.46.75:8443 --password xxx
"""
from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS  {name}" + (f"   {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"FAIL  {name}" + (f"   {detail}" if detail else ""))


def request(base: str, path: str, body: dict | None = None, token: str = ""):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + path, data=data, headers=headers)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=120, context=CTX) as resp:
            return resp.status, dict(resp.headers), resp.read(), (time.perf_counter() - started) * 1000
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read(), (time.perf_counter() - started) * 1000


def stream(base: str, question: str, token: str) -> tuple[int, list[dict], float, float]:
    data = json.dumps({"question": question, "session_id": "proxy-test"}).encode()
    req = urllib.request.Request(
        base + "/api/stream",
        data=data,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
    )
    started = time.perf_counter()
    first = 0.0
    events: list[dict] = []
    with urllib.request.urlopen(req, timeout=180, context=CTX) as resp:
        status = resp.status
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: "):
                continue
            if not first:
                first = (time.perf_counter() - started) * 1000
            events.append(json.loads(line[6:]))
    return status, events, first, (time.perf_counter() - started) * 1000


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="https://127.0.0.1:8443")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="")
    args = parser.parse_args()
    if not args.password:
        print("需要 --password（见 data/credentials.local.txt）")
        return 2

    status, headers, body, _ = request(args.base, "/api/health")
    health = json.loads(body) if status == 200 else {}
    check("代理可达 /api/health", status == 200, f"status={status}")
    check("health.config.require_login=True", bool(health.get("config", {}).get("require_login")),
          str(health.get("config", {}).get("require_login")))

    status, _, body, _ = request(args.base, "/")
    check("首页可打开", status == 200 and b'id="gate"' in body, f"status={status} bytes={len(body)}")

    status, _, body, _ = request(args.base, "/api/ask", {"question": "你好"})
    code = ""
    try:
        code = json.loads(body).get("error", "")
    except Exception:  # noqa: BLE001
        pass
    check("匿名提问被拦（401 login_required）", status == 401 and code == "login_required",
          f"status={status} error={code}")

    status, headers, body, _ = request(
        args.base, "/api/auth/login", {"username": args.user, "password": args.password}
    )
    token = ""
    cookie = headers.get("Set-Cookie", "")
    try:
        token = json.loads(body).get("token", "")
    except Exception:  # noqa: BLE001
        pass
    check("登录成功", status == 200 and bool(token), f"status={status}")
    check("Cookie 带 Secure（说明 X-Forwarded-Proto 生效）", "Secure" in cookie, cookie[:80])
    check("Cookie 带 HttpOnly", "HttpOnly" in cookie, cookie[:80])

    status, events, first, total = stream(args.base, "红石中继器怎么调延迟？", token)
    meta = next((e for e in events if e["type"] == "meta"), {})
    deltas = [e for e in events if e["type"] == "delta"]
    check("登录后流式问答可用", status == 200 and meta.get("gate") == "rag",
          f"status={status} gate={meta.get('gate')}")
    check("SSE 事件是逐条到的（未被缓冲）", len(deltas) > 10,
          f"delta={len(deltas)} 首字节 {first:.0f}ms 整段 {total:.0f}ms")
    check("首字节没有拖到整段结束", first < total * 0.8, f"首字节 {first:.0f}ms / 整段 {total:.0f}ms")

    print(f"\n{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
