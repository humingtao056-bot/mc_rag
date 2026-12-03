"""假模型桩：固定 token 数 + 固定每 token 延时，用来量并发曲线。

为什么需要它：接真模型时"首字节 4 秒"是上游在排队，测出来两条服务端几乎一样，
看不出线程模型的差别。换成延时确定的桩子，才能看到"10 路并发时线程版要 10 个线程
一直占着、异步版只要几个"。

    python scripts/fake_llm.py --port 8199 --tokens 40 --delay 0.05

行为（OpenAI 兼容）：
- ``POST /v1/chat/completions``：``stream=false`` 睡 tokens*delay 后返回整段；
  ``stream=true`` 每 delay 秒吐一个 ``data:`` chunk，最后 ``[DONE]``。
- 回答是固定文本（"桩" 重复），前 3 个 token 带一点区分度，方便肉眼看流式是否在动。
- ``GET /health``：返回当前在跑几个请求（看服务端到底并发到几路）。
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"inflight": 0, "peak": 0, "served": 0}
LOCK = threading.Lock()

TOKENS = 40
DELAY = 0.05


def _enter() -> None:
    with LOCK:
        STATE["inflight"] += 1
        STATE["peak"] = max(STATE["peak"], STATE["inflight"])


def _leave() -> None:
    with LOCK:
        STATE["inflight"] -= 1
        STATE["served"] += 1


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: ANN001
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/health"):
            with LOCK:
                self._json(200, dict(STATE))
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "bad json"})
            return

        tokens = int(payload.get("_tokens") or TOKENS)
        delay = float(payload.get("_delay") or DELAY)
        stream = bool(payload.get("stream"))

        _enter()
        try:
            if stream:
                self._stream(tokens, delay, payload.get("model") or "fake-model")
            else:
                time.sleep(tokens * delay)
                text = "桩" * tokens
                self._json(200, {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": payload.get("model") or "fake-model",
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": text}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": tokens,
                              "total_tokens": 20 + tokens},
                })
        finally:
            _leave()

    def _stream(self, tokens: int, delay: float, model: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        chunk_id = f"chatcmpl-fake-{int(time.time() * 1000)}"

        def send(payload: dict) -> None:
            self.wfile.write(f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.flush()

        try:
            for index in range(tokens):
                time.sleep(delay)
                send({
                    "id": chunk_id, "object": "chat.completion.chunk", "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": "桩" if index else "桩:"},
                                 "finish_reason": None}],
                })
            send({"id": chunk_id, "object": "chat.completion.chunk", "created": int(time.time()),
                  "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 20, "completion_tokens": tokens,
                            "total_tokens": 20 + tokens}})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256


def main() -> int:
    global TOKENS, DELAY
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8199)
    ap.add_argument("--tokens", type=int, default=40)
    ap.add_argument("--delay", type=float, default=0.05)
    args = ap.parse_args()
    TOKENS, DELAY = args.tokens, args.delay

    server = Server(("127.0.0.1", args.port), Handler)
    print(f"假模型桩已启动：http://127.0.0.1:{args.port}/v1  "
          f"（{TOKENS} tokens × {DELAY}s ≈ {TOKENS * DELAY:.1f}s/次）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
