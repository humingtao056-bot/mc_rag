"""论坛端到端自测：上传图片/文档 → 发帖 → 机器审核 → 管理员确认 → 公开列表。

用 python 直接调 HTTP，模拟浏览器的两段式（先传附件拿 id，再带 id 发帖）。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8090"
ROOT = Path(__file__).resolve().parent.parent


class Client:
    def __init__(self) -> None:
        self.cookie = ""

    def _req(self, method: str, path: str, data: bytes | None = None, headers: dict | None = None):
        hdrs = {"Content-Type": "application/json"} if data is not None else {}
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        hdrs.update(headers or {})
        req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                body = resp.read()
                for value in resp.headers.get_all("Set-Cookie") or []:
                    if value.startswith("mcrag_token="):
                        self.cookie = value.split(";", 1)[0]
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(body) if "json" in ctype else body)
        except urllib.error.HTTPError as exc:
            body = exc.read()
            try:
                return exc.code, json.loads(body)
            except ValueError:
                return exc.code, body[:200]

    def post_json(self, path: str, payload: dict):
        return self._req("POST", path, json.dumps(payload, ensure_ascii=False).encode(), {"Content-Type": "application/json"})

    def get(self, path: str):
        return self._req("GET", path)

    def upload(self, filename: str, data: bytes, mime: str):
        from urllib.parse import quote

        return self._req(
            "POST",
            "/api/media",
            data,
            {"Content-Type": mime, "X-Filename": quote(filename)},
        )


def main() -> int:
    tester = Client()
    admin = Client()

    code, data = tester.post_json("/api/auth/login", {"username": "tester", "password": "Tester@2026"})
    print("login tester:", code, (data.get("user") or {}).get("display_name") if isinstance(data, dict) else "")
    code, data = admin.post_json("/api/auth/login", {"username": "admin", "password": "McRag@2026"})
    print("login admin:", code, (data.get("user") or {}).get("role_label") if isinstance(data, dict) else "")

    # 1) 上传一张图 + 一份文档
    png = (ROOT / "logs" / "agent_answer2.png").read_bytes()
    code, data = tester.upload("红石截图.png", png, "image/png")
    print("upload image:", code, data.get("media", {}).get("id"), data.get("media", {}).get("width"), "x", data.get("media", {}).get("height"))
    image_id = data["media"]["id"]

    doc = (
        "红石中继器的延迟档位说明\n\n"
        "1 档 = 2 游戏刻，2 档 = 4 刻，3 档 = 6 刻，4 档 = 8 刻。\n"
        "串联两个中继器可以得到 10 游戏刻（8+2）的延迟，适合做慢速时钟。\n"
    ).encode("utf-8")
    code, data = tester.upload("中继器笔记.md", doc, "text/markdown")
    print("upload doc:", code, data.get("media", {}).get("id"), "text", len(data.get("media", {}).get("extract_text") or ""))
    doc_id = data["media"]["id"]

    # 2) 发一个正常的 MC 帖
    code, data = tester.post_json(
        "/api/posts",
        {
            "title": "红石中继器 4 个档位分别延迟多少刻？",
            "body": "整理了一张表：1 档 2 刻、2 档 4 刻、3 档 6 刻、4 档 8 刻。串联 4 档 + 1 档可以凑 10 刻，适合做 0.5 秒时钟。截图和笔记一起放上来。",
            "category": "redstone",
            "media_ids": [image_id, doc_id],
        },
    )
    post = data.get("post") or {}
    review = data.get("review") or {}
    print("create post:", code, "id", post.get("id"), "status", post.get("status"), "| decision", review.get("decision"))
    print("  reason:", review.get("reason"))
    print("  on_topic:", review.get("on_topic"), "score", review.get("topic_score"), "risk", review.get("risk"))
    print("  captions:", [c.get("caption") for c in review.get("captions") or []])
    print("  checks:", review.get("checks"), "elapsed", review.get("elapsed_ms"), "ms")
    good_id = post.get("id")

    # 3) 发一个明显跑题的帖（验证会被退）
    code, data = tester.post_json(
        "/api/posts",
        {
            "title": "求推荐考研数学网课",
            "body": "最近在准备考研，数学一直提不上来，有没有推荐的网课老师？顺便问一下英语作文怎么练。",
            "category": "general",
            "media_ids": [],
        },
    )
    off = data.get("post") or {}
    print("offtopic post:", code, "id", off.get("id"), "status", off.get("status"), "reason", off.get("reject_reason"))

    # 4) 发一个带联系方式的广告（验证规则轨）
    code, data = tester.post_json(
        "/api/posts",
        {
            "title": "出售 Minecraft 账号，便宜出",
            "body": "出售账号，加微信：mc_seller_2026 详聊，支持各种版本，先到先得。",
            "category": "general",
            "media_ids": [],
        },
    )
    ad = data.get("post") or {}
    print("ad post:", code, "id", ad.get("id"), "status", ad.get("status"), "reason", ad.get("reject_reason"))

    # 5) 非管理员不能审核
    code, data = tester.post_json(f"/api/posts/{good_id}/moderate", {"action": "publish"})
    print("tester moderate:", code, data.get("error") if isinstance(data, dict) else "")

    # 6) 管理员确认发布
    code, data = admin.post_json(f"/api/posts/{good_id}/moderate", {"action": "publish", "reason": "内容准确"})
    print("admin publish:", code, "status", (data.get("post") or {}).get("status"))

    # 7) 公开列表能看到
    anon = Client()
    code, data = anon.get("/api/posts?status=published&limit=5")
    ids = [p["id"] for p in (data.get("posts") or [])]
    print("public list:", code, "counts", data.get("counts"), "ids", ids[:5])

    # 8) 附件可下载
    code, blob = anon.get(f"/api/media/{image_id}")
    print("media download:", code, len(blob) if isinstance(blob, bytes) else blob)

    # 9) 未发布帖匿名看不到
    code, data = anon.get(f"/api/posts/{off.get('id')}")
    print("anon sees rejected post:", code, data.get("error") if isinstance(data, dict) else "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
