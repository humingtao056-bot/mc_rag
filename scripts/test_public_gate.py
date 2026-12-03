"""对外模式的行为回归：匿名必须处处被拦，登录后招呼语模板直答。

用法：
    python scripts/test_public_gate.py --base http://192.168.46.75:8091
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def call(base: str, path: str, payload: dict | None = None, token: str = "", timeout: int = 60):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method="POST" if data else "GET")
    if data:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return resp.status, body, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8091")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", required=True)
    args = parser.parse_args()

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    # 1. health 暴露 require_login，且页面带上闸门标记
    status, body, _ = call(args.base, "/api/health")
    health = json.loads(body or b"{}")
    check("health 可匿名访问", status == 200, str(status))
    check("health 声明 require_login", bool(health.get("config", {}).get("require_login")), str(health.get("config", {})))

    status, body, _ = call(args.base, "/")
    html = body.decode("utf-8", "replace")
    check("页面带登录闸门", 'id="gate"' in html and "先登录，再开工" in html, f"{len(html)} 字节")

    # 2. 匿名：所有会花钱的接口都必须是 401
    for path, payload in [
        ("/api/ask", {"question": "你好", "session_id": "gate-anon"}),
        ("/api/stream", {"question": "你好", "session_id": "gate-anon"}),
        ("/api/orchestrate", {"question": "你好", "session_id": "gate-anon"}),
        ("/api/create", {"question": "做个数据包，每 5 秒给最近的玩家一个苹果", "session_id": "gate-anon"}),
    ]:
        status, body, _ = call(args.base, path, payload)
        text = body.decode("utf-8", "replace")
        check(f"匿名被拦 {path}", status == 401 and "login_required" in text, f"{status} {text[:60]}")

    # 3. 登录
    status, body, _ = call(args.base, "/api/auth/login", {"username": args.username, "password": args.password})
    data = json.loads(body or b"{}")
    token = data.get("token") or ""
    check("登录成功", status == 200 and bool(token), str(status))
    if not token:
        for name, ok, detail in checks:
            print(("PASS  " if ok else "FAIL  ") + name + ("  " + detail if detail else ""))
        return 1

    # 4. 招呼语：走模板，应该很快且不消耗 token
    for question, gate in [("你好", "smalltalk"), ("谢谢", "smalltalk"), ("你叫什么名字", "smalltalk")]:
        started = time.perf_counter()
        status, body, _ = call(args.base, "/api/ask", {"question": question, "session_id": "gate-user"}, token)
        elapsed = (time.perf_counter() - started) * 1000
        out = json.loads(body or b"{}")
        ok = status == 200 and out.get("gate") == gate and not (out.get("usage") or {}).get("total_tokens")
        check(f"招呼语模板 {question}", ok, f"{out.get('gate')} {elapsed:.0f} ms tokens={(out.get('usage') or {}).get('total_tokens')}")

    # 5. 编排器入口也吃同一条规则
    status, body, _ = call(args.base, "/api/orchestrate", {"question": "再见", "session_id": "gate-user"}, token)
    out = json.loads(body or b"{}")
    check("编排器也走模板", status == 200 and out.get("gate") == "smalltalk",
          f"{out.get('gate')} / {(out.get('orchestrator') or {}).get('agent')}")

    # 6. 真问题不能被当成招呼语
    status, body, _ = call(args.base, "/api/ask", {"question": "你好，红石中继器怎么调延迟？", "session_id": "gate-user"}, token)
    out = json.loads(body or b"{}")
    check("带问题的招呼不吞掉", status == 200 and out.get("gate") in {"rag", "fqa", "low", "chitchat"},
          f"gate={out.get('gate')}")

    failed = [name for name, ok, _ in checks if not ok]
    for name, ok, detail in checks:
        print(("PASS  " if ok else "FAIL  ") + name + ("  " + detail if detail else ""))
    print(f"\n{len(checks) - len(failed)}/{len(checks)} 通过")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
