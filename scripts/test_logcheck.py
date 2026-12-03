"""日志识别（是不是 MC 的）判定自测：直接打 /api/logcheck 与 /api/diagnose。"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8090"

MC_CRASH = """---- Minecraft Crash Report ----
// Don't be sad, have a hug! <3

Time: 2026-11-15 12:00:00
Description: Initializing game

java.lang.NoSuchMethodError: 'net.minecraft.client.renderer.block.model.BlockModel net.minecraft.client.renderer.block.model.BlockModel.fromJson(net.minecraft.util.GsonHelper)'
\tat net.minecraft.client.Minecraft.<init>(Minecraft.java:512)
\tat net.fabricmc.loader.impl.game.minecraft.MinecraftGameProvider.launch(MinecraftGameProvider.java:480)
\tat net.fabricmc.loader.impl.launch.knot.Knot.launch(Knot.java:82)

A detailed walkthrough of the error, its code path and all known details is as follows:

Minecraft Version: 1.21.1
Launcher Version: 3.4.9
Java Version: 21.0.4, Microsoft

Suspected Mods: sodium-extra
--fml.mods "sodium:0.6.0,sodium-extra:0.5.9"
"""

MC_LOG = """[12:00:01] [main/INFO]: Loading Minecraft 1.20.1 with Fabric Loader 0.15.11
[12:00:02] [main/INFO]: Loading 42 mods:
\t- fabric-api 0.92.2
\t- create 0.5.1
[12:00:09] [Render thread/ERROR]: Failed to load shader pack
java.lang.RuntimeException: shader compile failed
\tat net.minecraft.client.renderer.ShaderInstance.<init>(ShaderInstance.java:120)
"""

PY_TRACEBACK = """Traceback (most recent call last):
  File "/srv/app/main.py", line 42, in <module>
    run()
  File "/srv/app/main.py", line 31, in run
    resp = client.get(url, timeout=3)
requests.exceptions.ConnectTimeout: HTTPSConnectionPool(host='api.example.com', port=443): Read timed out.
"""

SPRING = """2026-11-15 12:00:00.123 ERROR 1234 --- [nio-8080-exec-1] o.a.c.c.C.[.[.[/].[dispatcherServlet] : Servlet.service() threw exception
org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'orderService'
\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:555)
\tat org.springframework.context.support.AbstractApplicationContext.finishBeanFactoryInitialization(AbstractApplicationContext.java:936)
Caused by: java.lang.IllegalStateException: datasource not ready
"""

NODE = """TypeError: Cannot read properties of undefined (reading 'map')
    at renderList (/app/src/components/List.jsx:24:18)
    at Object.<anonymous> (/app/node_modules/react-dom/cjs/react-dom.development.js:16305:14)
    at process.processTicksAndRejections (node:internal/process/task_queues:95:5)
"""

GO = """panic: runtime error: invalid memory address or nil pointer dereference
[signal SIGSEGV: segmentation violation code=0x1 addr=0x0 pc=0x4b2c1a]

goroutine 1 [running]:
main.main()
\t/app/main.go:21 +0x1a
"""

LOOKALIKE = """Minecraft 启动失败，游戏崩溃了，怎么办啊，我装了 forge 但是进不去，谁能帮帮我，日志我找不到了。
"""

CASES = [
    ("MC 崩溃报告", MC_CRASH, True),
    ("MC 最新日志", MC_LOG, True),
    ("Python traceback", PY_TRACEBACK, False),
    ("Spring 业务报错", SPRING, False),
    ("Node.js 报错", NODE, False),
    ("Go panic", GO, False),
    ("只提到 MC 词但没有日志", LOOKALIKE, False),
]


def post(path, payload, timeout=90):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


def main():
    ok = 0
    for name, text, expect in CASES:
        code, data = post("/api/logcheck", {"text": text})
        got = bool(data.get("is_mc"))
        flag = "OK " if got == expect else "BAD"
        ok += got == expect
        print(f"{flag} {name:22s} is_mc={got!s:5s} score={data.get('score'):>2} conf={data.get('confidence')} "
              f"kind={data.get('kind'):12s} neg={data.get('negatives')}")

    print(f"\n识别准确 {ok}/{len(CASES)}")

    # 闸门是否真的挡住了业务日志（422 且不跑模型）
    code, data = post("/api/diagnose", {"report": PY_TRACEBACK})
    print("diagnose(Python) ->", code, data.get("code"), "|", data.get("error"))
    code, data = post("/api/diagnose", {"report": SPRING})
    print("diagnose(Spring) ->", code, data.get("code"), "|", data.get("error"))


if __name__ == "__main__":
    main()
