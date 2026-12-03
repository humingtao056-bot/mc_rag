# -*- coding: utf-8 -*-
"""验证反代场景：带 X-Forwarded-Proto: https 时 Cookie 是否自动加 Secure。"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request


def login(base: str, headers: dict) -> tuple[int, str]:
    """拿一个会下发 Cookie 的请求探一下：匿名的 /api/sessions 会发 mcrag_anon。"""
    req = urllib.request.Request(
        base.rstrip("/") + "/api/sessions",
        headers={"Accept": "application/json", **headers},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.headers.get("Set-Cookie") or ""
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Set-Cookie") or ""


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8091"
    plain, _ = login(base, {})
    https_status, https_cookie = login(base, {"X-Forwarded-Proto": "https"})
    print(f"不带转发头：状态 {plain}（错密码应 401）")
    print(f"带 X-Forwarded-Proto: https：状态 {https_status}，Set-Cookie 里 {'有' if 'Secure' in https_cookie else '没有'} Secure")
    print(f"  Set-Cookie: {https_cookie[:110] or '（空）'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
