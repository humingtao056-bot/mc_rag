"""HTTP 层：把 RagService 挂到标准库 http.server 上（不引第三方框架）。

路由：
- ``GET  /``            单页问答界面
- ``GET  /api/health``  各项依赖探活（embed/rerank/intent/milvus/fts）
- ``POST /api/ask``     ``{"question": "...", "top": 6, "doc_type": ""}`` → 答案 + 引用 + 耗时
- ``GET  /api/example`` 评测集里的几条示例问题（前端第一次加载时用不到也可以直接调）
"""

from __future__ import annotations

import json
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from base.logger import logger  # noqa: E402
from serve.page import INDEX_HTML  # noqa: E402
from serve.service import RagService  # noqa: E402

MAX_BODY = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "MCRAG/1.0"
    service: RagService  # 由 make_server 注入

    # -- 工具 -----------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError(f"请求体过大（{length} 字节）")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - 走我们自己的 logger
        logger.debug("%s - %s", self.address_string(), fmt % args)

    # -- 路由 -----------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            if path in ("/", "/index.html"):
                self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/api/health":
                self._json(200, self.service.health(deep=self.server.deep_health))
            elif path == "/api/config":
                self._json(200, self.service.health(deep=False)["config"])
            else:
                self._json(404, {"error": f"没有这个路径：{path}"})
        except Exception as exc:  # noqa: BLE001 - 服务不能因为一次请求挂掉
            logger.exception("GET %s 失败", path)
            self._json(500, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path != "/api/ask":
            self._json(404, {"error": f"没有这个路径：{path}"})
            return
        try:
            payload = self._read_json()
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"error": f"请求体不是合法 JSON：{exc}"})
            return

        question = (payload.get("question") or "").strip()
        if not question:
            self._json(400, {"error": "question 不能为空"})
            return
        if len(question) > 500:
            self._json(400, {"error": "问题太长（上限 500 字）"})
            return

        top = payload.get("top")
        doc_type = payload.get("doc_type")
        strategy = payload.get("strategy")
        logger.info("问答：%s", question[:120])
        try:
            result = self.service.answer(
                question,
                top=int(top) if top else None,
                doc_type=doc_type if isinstance(doc_type, str) else None,
                strategy=strategy if isinstance(strategy, str) else None,
            )
        except Exception as exc:  # noqa: BLE001 - 把失败原因结构化返回给前端
            logger.exception("问答失败：%s", question[:80])
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
            return
        self._json(200, result)

    def do_HEAD(self) -> None:  # noqa: N802
        self._send(200, b"", "text/html; charset=utf-8")


def make_server(host: str = "127.0.0.1", port: int = 8080,
                service: RagService | None = None, deep_health: bool = False) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"service": service or RagService()})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.deep_health = deep_health  # type: ignore[attr-defined]
    return server


def _lan_ip() -> str:
    """取本机在局域网里的地址（只用于打印，便于手机访问）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return ""


def serve(host: str, port: int, service: RagService, deep_health: bool = False) -> None:
    server = make_server(host, port, service, deep_health)
    lan = "" if host not in ("0.0.0.0", "::") else _lan_ip()
    logger.info("MC_RAG 服务已启动：http://%s:%d%s", host, port,
                f"（局域网 http://{lan}:{port}）" if lan else "")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("收到中断，正在关闭")
    finally:
        server.server_close()


__all__ = ["Handler", "make_server", "serve"]


if __name__ == "__main__":  # 手工调试用：python -m serve.app
    serve(os.environ.get("MC_RAG_HOST", "127.0.0.1"),
          int(os.environ.get("MC_RAG_PORT", "8080")), RagService())
