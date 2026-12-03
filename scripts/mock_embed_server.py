"""本地假的 Embeddings 服务，用来在没有 API key 时把整条链路跑通。

它实现了 OpenAI 兼容的 ``POST /v1/embeddings``（也接受 ``/embeddings``），
对每段文本返回一个**确定性**的伪向量（同一段文本永远得到同一个向量），
维度默认 1024，已做 L2 归一化。

用法::

    python scripts/mock_embed_server.py --port 8765
    # 另开一个窗口
    python scripts/embed_chunks.py --base-url http://127.0.0.1:8765/v1 --model mock-embed

注意：伪向量没有任何语义，只用于验证"切分 → 向量化 → 落盘 → 检索"的管道，
不能用来评估召回质量。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def fake_vector(text: str, dim: int) -> list[float]:
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    rng = random.Random(seed)
    values = [rng.gauss(0.0, 1.0) for _ in range(dim)]
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


class Handler(BaseHTTPRequestHandler):
    dim = 1024

    def log_message(self, fmt: str, *args) -> None:  # 静音，避免刷屏
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") in ("/health", "/v1/health"):
            self._send(200, {"status": "ok", "dim": self.dim})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.endswith("/embeddings"):
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return
        inputs = payload.get("input")
        if isinstance(inputs, str):
            inputs = [inputs]
        if not isinstance(inputs, list) or not inputs:
            self._send(400, {"error": "input must be a non-empty list"})
            return
        data = [
            {"object": "embedding", "index": index, "embedding": fake_vector(str(text), self.dim)}
            for index, text in enumerate(inputs)
        ]
        tokens = sum(max(1, len(str(text)) // 2) for text in inputs)
        self._send(
            200,
            {
                "object": "list",
                "data": data,
                "model": payload.get("model", "mock-embed"),
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            },
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="假的 OpenAI 兼容 embeddings 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--dim", type=int, default=1024)
    args = parser.parse_args()

    Handler.dim = args.dim
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"mock embeddings 服务已启动：http://{args.host}:{args.port}/v1 （维度 {args.dim}）")
    print("Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
