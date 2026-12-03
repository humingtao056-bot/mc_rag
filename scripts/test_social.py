"""互动功能自测：头像、点赞、收藏、评论。"""
from __future__ import annotations

import http.cookiejar
import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8090"


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, method, path, payload=None, headers=None):
        data = None
        hdrs = dict(headers or {})
        if payload is not None:
            data = json.dumps(payload).encode()
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=120) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "{}")

    def get(self, path):
        return self.req("GET", path)

    def post(self, path, payload=None):
        return self.req("POST", path, payload)


def main():
    a, b = Client(), Client()
    print("login tester:", a.post("/api/auth/login", {"username": "tester", "password": "Tester@2026"})[0])
    print("login admin:", b.post("/api/auth/login", {"username": "admin", "password": "McRag@2026"})[0])

    code, data = a.get("/api/avatars")
    palette = data.get("avatars") or []
    print("avatars:", code, len(palette), [x["key"] for x in palette[:5]], "→", palette[0])

    print("bad avatar:", a.post("/api/auth/avatar", {"avatar": "white"}))
    print("set avatar:", a.post("/api/auth/avatar", {"avatar": "teal"})[0])
    print("me:", a.get("/api/auth/me")[1]["user"]["avatar"], a.get("/api/auth/me")[1]["user"]["avatar_label"])

    posts = a.get("/api/posts?status=published")[1]["posts"]
    post_id = posts[0]["id"]
    print("post:", post_id, "likes", posts[0]["likes"], "fav", posts[0]["favorites"], "comments", posts[0]["comments"])

    print("like #1:", a.post(f"/api/posts/{post_id}/like")[1])
    print("like #2:", a.post(f"/api/posts/{post_id}/like")[1])
    print("fav #1:", a.post(f"/api/posts/{post_id}/favorite")[1])
    print("anon like:", Client().post(f"/api/posts/{post_id}/like"))

    print("comment:", a.post(f"/api/posts/{post_id}/comments", {"body": "这个表格很直观，串联那步能再画一下吗？"})[0])
    print("empty comment:", a.post(f"/api/posts/{post_id}/comments", {"body": "   "}))
    print("anon comment:", Client().post(f"/api/posts/{post_id}/comments", {"body": "hi"}))

    code, data = a.get(f"/api/posts/{post_id}")
    post = data["post"]
    print(
        "detail:",
        "likes", post["likes"], "liked", post["liked"],
        "fav", post["favorites"], "favorited", post["favorited"],
        "comments", len(post["comments"]), "needs_image_review", post["needs_image_review"],
    )
    print("comment sample:", post["comments"][-1]["author"]["display_name"], "|", post["comments"][-1]["body"][:20])

    print("my favorites:", len(a.get("/api/me/favorites")[1]["posts"]))
    print("refresh list:", a.get("/api/posts?status=published")[1]["posts"][0]["liked"])

    # 图片帖应该带 needs_image_review 标记
    with_image = [p for p in posts if p["media_count"]]
    print("image post:", with_image[0]["id"] if with_image else None,
          "needs_image_review:", with_image[0]["needs_image_review"] if with_image else None)


if __name__ == "__main__":
    main()
