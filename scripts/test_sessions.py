"""会话/记忆功能自测：多会话隔离、跨用户 403、轮数与摘要。

用法：python scripts/test_sessions.py [--base http://127.0.0.1:8090]
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import urllib.parse

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

BASE = "127.0.0.1:8090"


class Client:
    def __init__(self, name: str, cookie: str = "") -> None:
        self.name = name
        self.cookie = cookie

    def _conn(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(BASE, timeout=180)

    def request(self, method: str, path: str, body: dict | None = None):
        conn = self._conn()
        headers = {"Content-Type": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode()
        set_cookie = resp.getheader("Set-Cookie") or ""
        if set_cookie.startswith("mcrag_anon="):
            self.cookie = set_cookie.split(";")[0]
        conn.close()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"raw": raw[:200]}
        return resp.status, data

    def ask(self, question: str, session_id: str):
        return self.request("POST", "/api/ask", {"question": question, "session_id": session_id})


def check(label: str, ok: bool, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'} {label}{(' · ' + detail) if detail else ''}")
    return ok


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    BASE = args.base.replace("http://", "")

    ok = True
    a = Client("A")
    b = Client("B")

    status, data = a.request("GET", "/api/sessions")
    ok &= check("匿名 A 拿到列表 + 新 id", status == 200 and bool(data.get("new")), f"owner={data.get('owner')}")
    ok &= check("匿名 cookie 已下发", bool(a.cookie), a.cookie[:24])

    status, data = a.request("POST", "/api/sessions", {"title": "红石测试"})
    sid_a = (data.get("session") or {}).get("session_id", "")
    ok &= check("新建会话（UUID）", status == 201 and len(sid_a) == 36, sid_a)

    status, data = a.ask("红石中继器怎么调延迟？", sid_a)
    ok &= check("在会话里提问成功", status == 200 and bool(data.get("answer")), f"gate={data.get('gate')}")

    status, data = b.ask("潮涌核心怎么激活", sid_a)
    ok &= check("B 用 A 的会话 → 403", status == 403, str(data.get("error") or data.get("message"))[:40])

    status, data = a.request("GET", "/api/sessions")
    turns = next((s["turns"] for s in data["sessions"] if s["session_id"] == sid_a), -1)
    ok &= check("列表里能看到自己的会话与轮数", turns == 1, f"turns={turns}")

    status, data = b.request("GET", "/api/sessions")
    ok &= check("B 看不到 A 的会话", all(s["session_id"] != sid_a for s in data["sessions"]),
                f"B 有 {len(data['sessions'])} 条")

    status, data = a.request("POST", f"/api/sessions/{sid_a}/rename", {"title": "改个名"})
    ok &= check("重命名", status == 200 and bool(data.get("ok")))

    status, data = b.request("POST", f"/api/sessions/{sid_a}/delete")
    ok &= check("B 删 A 的会话 → 403", status == 403, str(data.get("error") or data.get("message"))[:40])

    status, data = a.request("POST", "/api/sessions", {})
    sid2 = (data.get("session") or {}).get("session_id", "")
    status, data = a.ask("刷怪笼怎么让怪物持续刷新？", sid2)
    status, data = a.request("GET", "/api/sessions")
    titles = {s["session_id"]: s["title"] for s in data["sessions"]}
    ok &= check("新会话按首问自动命名", "刷怪笼" in (titles.get(sid2) or ""), titles.get(sid2, ""))

    status, data = a.request("POST", f"/api/sessions/{sid2}/delete")
    ok &= check("删除自己的会话", status == 200 and bool(data.get("ok")))
    status, data = a.request("GET", "/api/sessions")
    ok &= check("删除后列表少一条", all(s["session_id"] != sid2 for s in data["sessions"]),
                f"剩 {len(data['sessions'])} 条")

    print("\n全部通过" if ok else "\n有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
