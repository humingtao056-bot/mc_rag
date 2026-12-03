# -*- coding: utf-8 -*-
"""验证 Redis 限流是"跨进程共享"的：两个实例、同一个 IP，计数应该连着数。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = os.environ.get("MC_RAG_PYTHON") or r"D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe"


def ask(port: int) -> tuple[int, str]:
    body = json.dumps({"question": "潮涌核心怎么激活", "session_id": f"rl-{port}-{time.time()}"}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/ask", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, "ok"
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read().decode())
        except Exception:  # noqa: BLE001
            data = {}
        return exc.code, data.get("scope") or data.get("error") or "?"


def spawn(port: int) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({
        # 用假 key 就够：这一套只验证限流，请求会被限流挡在调模型之前
        "DEEPSEEK_API_KEY": env.get("DEEPSEEK_API_KEY", "sk-fake-for-ratelimit-probe"),
        "MC_AGENT_PORT": str(port),
        "MC_AGENT_HOST": "127.0.0.1",
        "MC_RAG_REQUIRE_LOGIN": "0",
        "MC_RAG_RL_BACKEND": "redis",
        "MC_RAG_REDIS_PASSWORD": env.get("MC_RAG_REDIS_PASSWORD", "123456"),
        "MC_RAG_RL_IP": "2",
        "MC_RAG_RL_USER": "0",
        "MC_RAG_RL_GLOBAL": "1000",
        "MC_RAG_ANON_SHARED": "1",
    })
    log = open(ROOT / "logs" / f"rl_probe_{port}.log", "a", encoding="utf-8")
    return subprocess.Popen([PY, "-X", "utf8", "-m", "agent.asgi_app"], cwd=str(ROOT),
                            stdout=log, stderr=subprocess.STDOUT, env=env)


def wait_ready(port: int, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(1.0)
    return False


def main() -> int:
    a, b = 8097, 8098
    procs = []
    try:
        procs.append(spawn(a))
        print(f"实例 A :{a} 启动中…", "就绪" if wait_ready(a) else "没起来")
        print("A 第 1 次：", ask(a))
        print("A 第 2 次：", ask(a))
        print("A 第 3 次（应 429，ip 限额 2）：", ask(a))

        procs.append(spawn(b))
        print(f"实例 B :{b} 启动中…", "就绪" if wait_ready(b) else "没起来")
        print("B 第 1 次（同一 IP，计数应接着 A 的 3 → 直接 429）：", ask(b))
    finally:
        for proc in procs:
            proc.terminate()
        time.sleep(1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
