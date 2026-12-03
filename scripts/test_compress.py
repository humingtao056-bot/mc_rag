"""验证记忆压缩：同一会话多问几轮，后台应把老对话压成摘要。"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
import http.cookiejar
import urllib.request

BASE = "http://127.0.0.1:8090"
# 匿名会话靠 Cookie 认人：同一个 opener 才能接着用自己建的会话
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
DB = "data/agent_memory.sqlite3"

qs = [
    "潮涌核心怎么激活",
    "红石中继器怎么调延迟",
    "刷怪笼怎么让怪物持续刷新",
    "附魔台最高能附到多少级",
    "甘蔗怎么自动收割",
]


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body, ensure_ascii=False).encode(), headers={"Content-Type": "application/json"}
    )
    with OPENER.open(req, timeout=180) as resp:
        return json.loads(resp.read().decode())


def main() -> int:
    sid = post("/api/sessions", {"title": "压缩测试"})["session"]["session_id"]
    print("session", sid[:8])
    for q in qs:
        t = time.perf_counter()
        out = post("/api/ask", {"question": q, "session_id": sid})
        print(f"  {time.perf_counter() - t:5.1f}s gate={out.get('gate'):8s} {q}")
    print("等后台压缩…")
    summary = ""
    for _ in range(20):
        time.sleep(3)
        conn = sqlite3.connect(DB)
        try:
            row = conn.execute("SELECT summary FROM sessions WHERE session_id=?", (sid,)).fetchone()
            turns = conn.execute("SELECT COUNT(*) FROM turns WHERE session_id=?", (sid,)).fetchone()[0]
        finally:
            conn.close()
        summary = (row[0] if row else "") or ""
        if summary:
            print(f"压缩完成：{len(summary)} 字，turns={turns}")
            print(summary[:200])
            return 0
    print("未在 60 秒内看到摘要；turns =", turns)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
