"""一次把整条服务栈拉起来（或停掉、看状态）。

包含六个进程（**全部用同一个解释器**，见下）：

| 端口 | 进程 | 作用 |
| --- | --- | --- |
| 8100 | `scripts/serve_local_embed.py`  | bge-m3 向量（OpenAI 兼容 `/v1/embeddings`） |
| 8101 | `scripts/serve_local_rerank.py` | bge-reranker-large 打分 |
| 8102 | `scripts/serve_local_intent.py` | BERT 意图分类 |
| 8103 | `scripts/serve_local_sparse.py` | bge-m3 稀疏头（CPU） |
| 8080 | `scripts/serve_api.py`          | 一期问答 HTTP + 页面 |
| 8090 | `python -m agent.server`        | Agent 工作台（问答/路由/工具循环/排障/创作 + 登录） |

统一的解释器是 conda 的环境 `D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe`
（Python 3.12 + torch 2.5.1+cu121）。整条链路只用这一个环境：模型要 torch，其余只用标准库，
没必要再维护第二个解释器。要换解释器用环境变量 `MC_RAG_PYTHON` 覆盖。

    python scripts/start_stack.py            # 启动 + 等健康检查
    python scripts/start_stack.py --status   # 看各端口是否在跑
    python scripts/start_stack.py --stop     # 停掉本脚本拉起的进程
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS = PROJECT_ROOT / "logs"
PID_FILE = LOGS / "stack_pids.json"

# 全栈统一解释器：conda 3.12（带 torch），也是 README 里写的那个
DEFAULT_PYTHON = r"D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe"

SERVICES = {
    "embed": {"port": 8100, "script": "serve_local_embed.py", "health": "http://127.0.0.1:8100/v1/models",
              "args": ["--no-sparse"], "note": "稀疏头单独跑在 8103（CPU），避免 8 GB 显存里塞两份 bge-m3"},
    "rerank": {"port": 8101, "script": "serve_local_rerank.py", "health": "http://127.0.0.1:8101/health"},
    "intent": {"port": 8102, "script": "serve_local_intent.py", "health": "http://127.0.0.1:8102/health"},
    "sparse": {"port": 8103, "script": "serve_local_sparse.py", "health": "http://127.0.0.1:8103/health",
               "args": ["--device", "cpu"]},
    "api": {"port": 8080, "script": "serve_api.py", "health": "http://127.0.0.1:8080/api/health"},
    "agent": {"port": 8090, "module": "agent.server", "health": "http://127.0.0.1:8090/api/health",
              "note": "Agent 工作台：问答/自动路由/排障/创作/论坛 + 登录（线程版）"},
    "asgi": {"port": 8091, "module": "agent.asgi_app", "health": "http://127.0.0.1:8091/api/health",
             "note": "同一套路由挂在 uvicorn 上（有界并发 + 优雅停机），可用 --asgi 用它顶替 agent"},
}


def python_exe() -> str:
    """整条栈共用的解释器。"""
    candidate = os.environ.get("MC_RAG_PYTHON") or DEFAULT_PYTHON
    if Path(candidate).exists():
        return candidate
    print(f"找不到解释器 {candidate}，退回当前进程的 {sys.executable}（用 MC_RAG_PYTHON 可指定）")
    return sys.executable


def healthy(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 本机地址
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def load_pids() -> dict:
    if not PID_FILE.exists():
        return {}
    try:
        return json.loads(PID_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_pids(pids: dict) -> None:
    LOGS.mkdir(exist_ok=True)
    PID_FILE.write_text(json.dumps(pids, ensure_ascii=False, indent=2), encoding="utf-8")


def start(name: str, cfg: dict, extra: list[str], wait: float) -> int | None:
    if healthy(cfg["health"]):
        print(f"[{name}] 已在 {cfg['port']} 上运行，跳过")
        return None
    python = python_exe()
    if not Path(python).exists():
        print(f"[{name}] 找不到解释器：{python}（用 MC_RAG_PYTHON 指定）")
        return None
    log_path = LOGS / f"stack_{name}.log"
    LOGS.mkdir(exist_ok=True)
    if cfg.get("module"):
        cmd = [python, "-X", "utf8", "-m", cfg["module"], *extra]
    else:
        cmd = [python, "-X", "utf8", str(PROJECT_ROOT / "scripts" / cfg["script"]), *extra]
    handle = log_path.open("a", encoding="utf-8")
    proc = subprocess.Popen(cmd, cwd=str(PROJECT_ROOT), stdout=handle, stderr=subprocess.STDOUT)
    print(f"[{name}] 启动 pid={proc.pid}，日志 {log_path.name}")
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            print(f"[{name}] 进程退出了（exit={proc.returncode}），看 {log_path.name}")
            return proc.pid
        if healthy(cfg["health"]):
            print(f"[{name}] 就绪：{cfg['health']}")
            return proc.pid
        time.sleep(1.0)
    print(f"[{name}] 等了 {wait:.0f}s 还没就绪，继续（可看 {log_path.name}）")
    return proc.pid


def apply_public_env() -> None:
    """--public：把 Agent 服务放到局域网上，并打开对外必需的几个开关。

    只动 Agent 进程（模型服务仍然只听 127.0.0.1），因为它才是别人要连的入口。
    """
    os.environ["MC_AGENT_HOST"] = "0.0.0.0"
    os.environ.setdefault("MC_RAG_REQUIRE_LOGIN", "1")
    os.environ.setdefault("MC_RAG_TRUST_PROXY", "1")
    os.environ.setdefault("MC_RAG_RL_BACKEND", "redis")
    print("对外模式：监听 0.0.0.0，强制登录，限流走 Redis（连不上会自动退回进程内）")


def cmd_start(args) -> int:
    pids = load_pids()
    if getattr(args, "public", False):
        apply_public_env()
    # 默认起 8091 的 ASGI 版（异步流式、有界并发、可优雅停机）；--threaded 才起 8090 的旧版做对照
    agent_service = "agent" if getattr(args, "threaded", False) else "asgi"
    plan = ["embed", "rerank", "intent", "sparse", "api", agent_service]
    for name in plan:
        cfg = SERVICES[name]
        extra: list[str] = list(cfg.get("args") or [])
        if name == "api":
            extra = ["--port", str(cfg["port"])]
        pid = start(name, cfg, extra, wait=args.wait if name not in ("api", "agent", "asgi") else 8)
        if pid:
            pids[name] = pid
            save_pids(pids)
    print()
    port = SERVICES[agent_service]["port"]
    host = "127.0.0.1" if not getattr(args, "public", False) else None
    if host:
        print(f"Agent 工作台（{'ASGI' if agent_service == 'asgi' else '线程版'}）：http://127.0.0.1:{port}")
    else:
        import socket as _socket

        ips = []
        try:
            for info in _socket.getaddrinfo(_socket.gethostname(), None, _socket.AF_INET):
                ip = info[4][0]
                if not ip.startswith("127.") and ip not in ips:
                    ips.append(ip)
        except OSError:
            pass
        print(f"Agent 工作台（对外）：" + (f"http://{ips[0]}:{port}" if ips else f"http://<本机IP>:{port}"))
        print(f"  防火墙要放行 {port}（管理员 PowerShell 跑一次）：")
        print(f'  netsh advfirewall firewall add rule name="MC_RAG-Agent-{port}" dir=in action=allow protocol=TCP localport={port}')
        print("  具体自检：python scripts/public_check.py")
    print("问答页面：http://127.0.0.1:8080")
    print("停掉：python scripts/start_stack.py --stop")
    return 0


def cmd_stop(_args) -> int:
    pids = load_pids()
    if not pids:
        print("没有记录到本脚本拉起的进程")
        return 0
    for name, pid in pids.items():
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"[{name}] 已停止 pid={pid}")
        except Exception as exc:  # noqa: BLE001
            print(f"[{name}] 停止失败：{exc}")
    PID_FILE.unlink(missing_ok=True)
    return 0


def cmd_status(_args) -> int:
    for name, cfg in SERVICES.items():
        ok = healthy(cfg["health"])
        print(f"{name:7s} :{cfg['port']:<5d} {'✔' if ok else '✘'}  {cfg['health']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="MC_RAG 服务栈（模型服务 + 问答服务）")
    parser.add_argument("--stop", action="store_true", help="停掉本脚本拉起的进程")
    parser.add_argument("--status", action="store_true", help="只打印各服务健康状态")
    parser.add_argument("--wait", type=float, default=90, help="每个模型服务最长等待秒数")
    parser.add_argument("--threaded", action="store_true",
                        help="Agent 用 8090 的线程版（默认用 8091 的 ASGI 版）")
    parser.add_argument("--asgi", action="store_true", help="兼容旧参数：等价于默认行为（用 8091）")
    parser.add_argument("--public", action="store_true",
                        help="对外模式：监听 0.0.0.0 + 强制登录 + Redis 限流（模型服务仍只听本机）")
    args = parser.parse_args()
    if args.stop:
        return cmd_stop(args)
    if args.status:
        return cmd_status(args)
    return cmd_start(args)


if __name__ == "__main__":
    raise SystemExit(main())
