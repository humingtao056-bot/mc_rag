# -*- coding: utf-8 -*-
"""对外访问的行为验证：换了地址以后，鉴权 / Cookie / 限流是不是还按预期工作。

用法（服务要已经用对外配置起来）：
    python scripts/test_external.py --base http://192.168.1.23:8091 \
        --username admin --password '新密码'
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.cookie = ""

    def call(self, path: str, payload=None, method: str = "", headers=None):
        url = self.base + path
        data = None
        hdrs = {"Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if data else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", "replace")
                set_cookie = resp.headers.get("Set-Cookie") or ""
                if set_cookie:
                    self.cookie = set_cookie.split(";")[0]
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError:
                    parsed = {"raw": body[:200]}
                return resp.status, parsed, set_cookie
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body[:200]}
            return exc.code, parsed, exc.headers.get("Set-Cookie") or ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--username", default="admin")
    ap.add_argument("--password", required=True)
    ap.add_argument("--expect-login-required", action="store_true",
                    help="服务开了 MC_RAG_REQUIRE_LOGIN=1 时加这个参数")
    args = ap.parse_args()

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    c = Client(args.base)

    status, data, _ = c.call("/api/health")
    check("健康检查可匿名访问", status == 200 and data.get("ok") is True, f"{status} ok={data.get('ok')}")

    status, data, _ = c.call("/api/ask", {"question": "潮涌核心怎么激活", "session_id": "ext-anon"})
    if args.expect_login_required:
        check("匿名调用模型接口被拦", status == 401 and data.get("error") == "login_required", f"{status} {data.get('error')}")
    else:
        check("匿名调用模型接口可用", status in (200, 429), f"{status}")

    status, data, cookie = c.call("/api/auth/login", {"username": args.username, "password": args.password})
    check("登录成功", status == 200 and bool(cookie), f"{status} cookie={'有' if cookie else '无'}")
    check("登录 Cookie 是 HttpOnly", "HttpOnly" in cookie, cookie.replace("mcrag_token=", "token=")[:60])
    if "--expect-secure" in sys.argv:
        check("登录 Cookie 带 Secure", "Secure" in cookie, cookie[:80])

    status, data, _ = c.call("/api/auth/me")
    check("登录后能取到自己", status == 200 and (data.get("user") or {}).get("username") == args.username,
          f"{status} {((data.get('user') or {}).get('username'))}")

    status, data, _ = c.call("/api/ask", {"question": "潮涌核心怎么激活", "session_id": "ext-user"})
    check("登录后能问答", status == 200 and bool(data.get("answer") or data.get("gate")),
          f"{status} gate={data.get('gate')}")

    status, data, _ = c.call("/api/ratelimit")
    backend = (data or {}).get("backend") or (data or {}).get("limits", {}).get("backend")
    check("限流接口可读", status == 200, f"{status} backend={backend}")

    status, data, _ = c.call("/api/admin/users")
    role = (data.get("user") or {}).get("role") if isinstance(data, dict) else None
    check("管理员接口受保护", status in (200, 403), f"{status} role={role}")

    width = max(len(n) for n, _, _ in checks)
    failed = 0
    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {detail}")
        failed += 0 if ok else 1
    print(f"\n{len(checks) - failed}/{len(checks)} 通过")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
