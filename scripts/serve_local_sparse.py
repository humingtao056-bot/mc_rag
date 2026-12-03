"""bge-m3 稀疏权重的 HTTP 服务（默认跑 CPU）。

为什么单独一个进程：GPU 上已经挤着 embedding / 重排 / 意图三个服务，8 GB 显存里再塞
第二份 bge-m3 会 OOM（实测 `Tried to allocate 490.00 MiB`）；把稀疏头那一半放到 CPU，
单条查询 100–300 ms，评测 64 条完全够用，也不会和 GPU 服务抢显存。

接口（和 `scripts/serve_local_embed.py` 的 `/sparse` 完全一致）::

    POST /sparse {"input": ["文本"], "min_weight": 0.001, "max_tokens": 128}
    → {"model": "bge-m3", "data": [{"index": 0, "weights": {"37336": 0.17}}], "elapsed_ms": 120}
    GET /health → {"status": "ok", "device": "cpu", "model": "bge-m3"}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from embed_sparse import SparseEncoder  # noqa: E402

DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "models", "bge-m3")

_encoder: SparseEncoder | None = None
_lock = threading.Lock()


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalSparse/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.rstrip("/") in ("/health", "/v1/models"):
            self._send(200, {"status": "ok", "model": "bge-m3", "device": _encoder.device})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):  # noqa: N802
        if not self.path.rstrip("/").endswith("/sparse"):
            self._send(404, {"error": {"message": "not found"}})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception as exc:  # noqa: BLE001
            self._send(400, {"error": {"message": f"bad json: {exc}"}})
            return
        raw = payload.get("input")
        texts = [raw] if isinstance(raw, str) else [str(x) for x in raw] if isinstance(raw, list) else None
        if not texts:
            self._send(400, {"error": {"message": "input must be string or list"}})
            return
        started = time.time()
        try:
            with _lock:
                rows = _encoder.encode(
                    texts,
                    min_weight=float(payload.get("min_weight", 0.001)),
                    max_tokens=int(payload.get("max_tokens", 128)),
                )
        except Exception as exc:  # noqa: BLE001
            log(f"稀疏编码失败：{exc}")
            self._send(500, {"error": {"message": str(exc)}})
            return
        self._send(200, {
            "model": "bge-m3",
            "data": [{"index": i, "weights": {str(k): round(v, 5) for k, v in row.items()}}
                     for i, row in enumerate(rows)],
            "elapsed_ms": int((time.time() - started) * 1000),
        })


def main() -> int:
    parser = argparse.ArgumentParser(description="bge-m3 稀疏权重服务（默认 CPU）")
    parser.add_argument("--model-dir", default=DEFAULT_MODEL)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8103)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--max-len", type=int, default=384)
    args = parser.parse_args()

    global _encoder
    log(f"加载 bge-m3 稀疏头：{args.model_dir}（device={args.device}）")
    _encoder = SparseEncoder(args.model_dir, device=args.device, max_len=args.max_len)
    log(f"就绪，监听 http://{args.host}:{args.port}/sparse")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("收到中断，退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
