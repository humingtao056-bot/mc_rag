"""压测用两个实例：pytest 风格的结论表见 README。

8094 = ASGI（默认线程上限 32、流式上限 64），8095 = 线程版；
两个都指向假模型桩 8199，限流关闭，FAQ 关闭，这样耗时只由"2 秒生成"决定。
"""
import os
import subprocess
import sys
import time
import urllib.request

PY = r"D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe"
ROOT = r"D:\work\MC_RAG"


def env(port, module, extra=None):
    e = os.environ.copy()
    e.update({
        "DEEPSEEK_API_KEY": "sk-fake-for-stub",
        "MC_AGENT_LLM_BASE_URL": "http://127.0.0.1:8199/v1",
        "MC_RAG_RL_GLOBAL": "0",
        "MC_RAG_RL_IP": "0",
        "MC_RAG_RL_USER": "0",
        "MC_AGENT_USE_FQA": "0",
        "MC_AGENT_PORT": str(port),
        "PYTHONIOENCODING": "utf-8",
    })
    if extra:
        e.update(extra)
    return e


def start(port, module, extra=None):
    log = open(os.path.join(ROOT, "logs", f"bench_{port}.log"), "wb")
    return subprocess.Popen([PY, "-X", "utf8", "-m", module], cwd=ROOT,
                            env=env(port, module, extra), stdout=log, stderr=log)


def wait(port, timeout=40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


if __name__ == "__main__":
    procs = [start(8094, "agent.asgi_app", {"MC_RAG_MAX_STREAMS": "64", "MC_RAG_ASGI_THREADS": "32"}),
             start(8095, "agent.server")]
    for port in (8094, 8095):
        print(port, "ready" if wait(port) else "TIMEOUT")
    print("pids", [p.pid for p in procs])
    print("stop with: taskkill /PID <pid> /F")
    sys.exit(0)
