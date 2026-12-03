"""浮窗（农历/公告）接口自测。"""
from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8090"


class C:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
        try:
            with self.op.open(r, timeout=60) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "{}")


def main():
    anon, admin, tester = C(), C(), C()
    code, data = anon.req("GET", "/api/notice")
    print("notice:", code, data["mode"], data["almanac"]["lunar_date"], data["almanac"]["ganzhi_day"],
          data["almanac"]["officer"], "宜", "/".join(data["almanac"]["yi"])[:20], "忌", "/".join(data["almanac"]["ji"])[:20])

    print("login admin:", admin.req("POST", "/api/auth/login", {"username": "admin", "password": "McRag@2026"})[0])
    print("login tester:", tester.req("POST", "/api/auth/login", {"username": "tester", "password": "Tester@2026"})[0])

    print("tester save:", tester.req("POST", "/api/admin/notice", {"mode": "text", "title": "x", "text": "y"}))
    print("bad mode:", admin.req("POST", "/api/admin/notice", {"mode": "banner"}))

    code, data = admin.req("POST", "/api/admin/notice", {
        "mode": "text",
        "title": "周末红石大赛",
        "text": "本周六 20:00 开服，主题：15 分钟内做出 10 刻延迟。\n报名在论坛「综合讨论」发帖即可。",
        "link": "https://www.mcmod.cn/",
        "link_text": "参考玩法",
    })
    print("save text:", code, data["mode"], data["title"], len(data["text"]))

    code, data = anon.req("GET", "/api/notice")
    print("public sees:", code, data["mode"], data["title"], data["link_text"], "almanac is", data["almanac"])

    print("back to almanac:", admin.req("POST", "/api/admin/notice", {"mode": "almanac"})[0])
    print("off:", admin.req("POST", "/api/admin/notice", {"mode": "off"})[1]["mode"])
    print("restore:", admin.req("POST", "/api/admin/notice", {"mode": "almanac"})[1]["mode"])


if __name__ == "__main__":
    main()
