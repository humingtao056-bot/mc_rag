# -*- coding: utf-8 -*-
"""对外访问自检：本机地址、环境开关、防火墙规则、安全项。

用法：
    python scripts/public_check.py
    python scripts/public_check.py --port 8091
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import urllib.request

RULE = "MC_RAG-Agent-8091"


def lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    if not ips:
        # 兜底：连一个公网地址看出口网卡（UDP 不会真的发包）
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
            s.close()
        except OSError:
            pass
    return ips


def firewall_rule() -> str:
    try:
        out = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={RULE}"],
            capture_output=True, text=True, timeout=20,
        )
        text = (out.stdout or "") + (out.stderr or "")
        if "No rules match" in text or "没有与指定条件相匹配的规则" in text:
            return "missing"
        return "present" if out.returncode == 0 else "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def health(port: int, host: str) -> dict:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=5) as r:
            return json.loads(r.read().decode())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:120]}


def live_probe(port: int, host: str = "127.0.0.1") -> dict:
    """问一次匿名问题，看服务端真实的开关状态（比读本进程 os.environ 可靠：
    服务可能是用别的 shell / --public 起的）。"""
    body = json.dumps({"question": "潮涌核心怎么激活", "session_id": "public-check-probe"}).encode()
    req = urllib.request.Request(
        f"http://{host}:{port}/api/ask", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return {"status": resp.status, "require_login": False, "note": "匿名可以调模型接口"}
    except Exception as exc:  # noqa: BLE001
        status = getattr(exc, "code", 0)
        detail = ""
        if status:
            try:
                detail = json.loads(exc.read().decode("utf-8", "replace")).get("error") or ""
            except Exception:  # noqa: BLE001
                pass
        if status == 401 and detail == "login_required":
            return {"status": status, "require_login": True, "note": "匿名被要求登录（符合对外配置）"}
        return {"status": status, "require_login": None, "note": f"探测结果异常：{detail or exc}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("MC_AGENT_PORT", "8091")))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    ips = lan_ips()
    flags = {
        "MC_RAG_REQUIRE_LOGIN": os.environ.get("MC_RAG_REQUIRE_LOGIN", ""),
        "MC_RAG_COOKIE_SECURE": os.environ.get("MC_RAG_COOKIE_SECURE", ""),
        "MC_RAG_TRUST_PROXY": os.environ.get("MC_RAG_TRUST_PROXY", ""),
        "MC_RAG_RL_BACKEND": os.environ.get("MC_RAG_RL_BACKEND", "memory"),
        "MC_RAG_TLS_CERT": os.environ.get("MC_RAG_TLS_CERT", ""),
    }
    report = {
        "lan_ips": ips,
        "port": args.port,
        "firewall_rule": firewall_rule(),
        "env": flags,
        "health_localhost": health(args.port, "127.0.0.1"),
        "health_lan": health(args.port, ips[0]) if ips else None,
        "live": live_probe(args.port),
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"本机局域网地址：{', '.join(ips) or '（没探测到）'}")
    print(f"服务端口：{args.port}")
    for ip in ips:
        print(f"  别人访问：http://{ip}:{args.port}/")
    print()
    print("开关：")
    for key, value in flags.items():
        print(f"  {key} = {value or '（未设置）'}")
    print()
    state = report["firewall_rule"]
    print(f"防火墙规则 {RULE}：{state}")
    if state == "missing":
        print("  放行命令（管理员 PowerShell 里跑一次）：")
        print(f'  netsh advfirewall firewall add rule name="{RULE}" dir=in action=allow protocol=TCP localport={args.port}')
    print()
    for label in ("health_localhost", "health_lan"):
        data = report[label] or {}
        print(f"{label}: ok={data.get('ok')} " + (data.get("error") or ""))
    live = report["live"]
    print(f"实际行为：{live['note']}（HTTP {live['status']}）")
    print()

    warn = []
    require_login = live.get("require_login")
    if require_login is False:
        warn.append("实测匿名可以调用模型接口：对外前务必用 --public（或设 MC_RAG_REQUIRE_LOGIN=1）")
    if flags["MC_RAG_RL_BACKEND"] != "redis" and not require_login:
        warn.append("限流是进程内计数（当前 shell 未设 MC_RAG_RL_BACKEND=redis；服务端可能已设）")
    if not flags["MC_RAG_TLS_CERT"]:
        warn.append("没配 TLS：HTTP 明文传输，公网必须加反代 HTTPS 或自签证书")
    if flags["MC_RAG_COOKIE_SECURE"] and not flags["MC_RAG_TLS_CERT"]:
        warn.append("开了 COOKIE_SECURE 但没 TLS：浏览器会拒收 Cookie，登录会失效")
    if warn:
        print("注意：")
        for line in warn:
            print(f"  - {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
