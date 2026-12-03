#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""反代 HTTPS 的启停（Caddy）。默认不启动，需要时才跑。

用法：
    python scripts/start_proxy.py            # 起 8443 上的 HTTPS 反代
    python scripts/start_proxy.py --status   # 看端口、证书、经代理的健康检查
    python scripts/start_proxy.py --stop     # 停
    python scripts/start_proxy.py --check    # 只校验 Caddyfile 语法

设计说明：
- 后端（8091）监听 127.0.0.1，本代理负责在外面加一层 TLS，并把
  X-Forwarded-Proto: https 传给后端，后端据此给 Cookie 补 Secure。
- 证书由 Caddy 的 tls internal 自己签发，仓库里不放私钥。
- 不做自启、不注册服务：要停就直接 --stop 或关掉终端。
"""
from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "deploy" / "Caddyfile"
BIN_DIR = ROOT / "deploy" / "bin"
LOG = ROOT / "logs" / "caddy.log"
ACCESS_LOG = ROOT / "logs" / "caddy-access.log"
PORT = int(os.environ.get("MC_RAG_PROXY_PORT", "8443"))
UPSTREAM = os.environ.get("MC_RAG_PROXY_UPSTREAM", "127.0.0.1:8091")


def find_caddy() -> Path | None:
    for name in ("caddy.exe", "caddy"):
        candidate = BIN_DIR / name
        if candidate.is_file():
            return candidate
    from shutil import which

    found = which("caddy")
    return Path(found) if found else None


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def proxy_addrs() -> str:
    """把本机所有 IPv4 + localhost 拼成 Caddyfile 的站点地址列表。

    证书是签给具体名字/IP 的，地址必须列出来；DHCP 换了地址就重跑一次本脚本。
    """
    hosts = ["127.0.0.1", "localhost"]
    for ip in local_ips():
        if ip not in hosts:
            hosts.append(ip)
    return ", ".join(f"{host}:{PORT}" for host in hosts)


def caddy_env() -> dict[str, str]:
    env = dict(os.environ)
    env["MC_RAG_PROXY_ADDRS"] = proxy_addrs()
    return env


def tls_ok(port: int, host: str = "127.0.0.1", timeout: float = 2.0) -> bool:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                return bool(tls.version())
    except OSError:
        return False


def probe(base: str) -> dict:
    out: dict = {}
    for path in ("/api/health", "/"):
        try:
            req = urllib.request.Request(base + path, headers={"Accept": "*/*"})
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                raw = resp.read()
                out[path] = {"status": resp.status, "bytes": len(raw)}
        except urllib.error.HTTPError as exc:
            out[path] = {"status": exc.code, "error": exc.reason}
        except Exception as exc:  # noqa: BLE001
            out[path] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


def anon_ask(base: str) -> dict:
    """匿名提问应当被 401 拦住；返回状态码用来判断闸门是否生效。"""
    body = json.dumps({"question": "你好"}).encode()
    req = urllib.request.Request(
        base + "/api/ask",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            return {"status": resp.status, "body": resp.read(200).decode("utf-8", "replace")}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "body": exc.read(200).decode("utf-8", "replace")}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def cmd_check(caddy: Path) -> int:
    proc = subprocess.run(
        [str(caddy), "validate", "--config", str(CONFIG), "--adapter", "caddyfile"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=caddy_env(),
    )
    print(proc.stdout.strip())
    if proc.stderr.strip():
        print(proc.stderr.strip())
    print("Caddyfile 语法校验：", "通过" if proc.returncode == 0 else f"失败（exit {proc.returncode}）")
    return proc.returncode


def cmd_start(caddy: Path) -> int:
    if not CONFIG.is_file():
        print(f"缺少配置文件：{CONFIG}")
        return 2
    if tls_ok(PORT):
        print(f"端口 {PORT} 上已经有 TLS 服务在跑，先 --stop 再启动。")
        return 3
    if not port_open(8091):
        print("后端 8091 没起。先跑：python scripts/start_stack.py --public")
        return 4
    if cmd_check(caddy) != 0:
        return 5

    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("ab") as log:
        log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} start ===\n".encode("utf-8"))
        log.flush()
        proc = subprocess.Popen(
            [str(caddy), "run", "--config", str(CONFIG), "--adapter", "caddyfile"],
            cwd=str(ROOT),
            stdout=log,
            stderr=subprocess.STDOUT,
            env=caddy_env(),
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    for _ in range(60):
        if tls_ok(PORT):
            break
        if proc.poll() is not None:
            print(f"caddy 启动失败（exit {proc.returncode}），日志：{LOG}")
            return 6
        time.sleep(0.5)
    else:
        print(f"等了 30 秒仍没握手成功，看日志：{LOG}")
        return 7

    print(f"caddy 已启动 pid={proc.pid}，上游 {UPSTREAM}")
    print(f"  日志：{LOG}")
    print(f"  访问日志：{ACCESS_LOG}")
    for ip in local_ips():
        print(f"  https://{ip}:{PORT}/")
    print("  首次打开浏览器会提示证书不受信任：选“继续访问”，")
    print(f"  或以管理员执行一次 {BIN_DIR / 'caddy.exe'} trust 把内部 CA 装进系统。")
    print(f"  停止：python scripts/start_proxy.py --stop")
    return 0


def _caddy_pids() -> list[int]:
    script = (
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'caddy.exe' } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [int(x) for x in proc.stdout.split() if x.strip().isdigit()]


def cmd_stop() -> int:
    pids = _caddy_pids()
    if not pids:
        print("没有在跑的 caddy 进程。")
        return 0
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        print(f"已停止 caddy pid={pid}")
    time.sleep(0.5)
    print("端口 8443 占用：", "仍有进程" if tls_ok(PORT) else "已释放")
    return 0


def cmd_status() -> int:
    caddy = find_caddy()
    base = f"https://127.0.0.1:{PORT}"
    print("caddy 二进制：", caddy or "未找到（deploy/bin/caddy.exe 或 PATH）")
    print(f"配置：{CONFIG} 存在={CONFIG.is_file()}")
    print("证书地址：", proxy_addrs())
    print(f"TLS 监听 {PORT}：", "✔" if tls_ok(PORT) else "✘")
    print(f"后端 {UPSTREAM}：", "✔" if port_open(8091) else "✘")
    if tls_ok(PORT):
        print("经代理探测：", json.dumps(probe(base), ensure_ascii=False))
        print("匿名 /api/ask：", json.dumps(anon_ask(base), ensure_ascii=False))
        print("提示：Cookie 是否带 Secure 只有在登录成功时才看得到，"
              "用 scripts/public_check.py --base 检查更全。")
    return 0


def main() -> int:
    caddy = find_caddy()
    if "--stop" in sys.argv:
        return cmd_stop()
    if "--status" in sys.argv:
        return cmd_status()
    if not caddy:
        print("没找到 caddy。")
        print("  把 caddy.exe 放到 deploy\\bin\\caddy.exe，或安装后加入 PATH。")
        print("  下载：https://caddyserver.com/download")
        return 1
    if "--check" in sys.argv:
        return cmd_check(caddy)
    return cmd_start(caddy)


if __name__ == "__main__":
    sys.exit(main())
