"""本地 bge-reranker-large 精排服务（GPU），返回 DashScope 风格的 JSON。

为什么单独起服务：检索/问答那些进程不需要常驻显存，模型留在独立进程里可以一直热着，
也避免 8 GB 显存里塞两份 bge-m3。接口对齐 DashScope 的
`/rerank`，这样 `rerank/client.py` 里的客户端可以复用同一套解析逻辑。

用法::

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py -X utf8 scripts\\serve_local_rerank.py --port 8101

接口::

    POST /rerank
    {"query": "红石中继器怎么调延迟", "documents": ["...", "..."], "top_n": 10}
    →
    {"output": {"results": [{"index": 3, "relevance_score": 0.93}, ...]},
     "usage": {"total_tokens": 1234}, "model": "bge-reranker-large"}
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "models", "bge-reranker-large")

_model = None
_tokenizer = None
_torch = None
_lock = threading.Lock()
_max_length = 512


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load(model_dir: str, device: str) -> None:
    global _model, _tokenizer, _torch
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    _torch = torch
    if device.startswith("cuda") and not torch.cuda.is_available():
        log("CUDA 不可用，使用 CPU")
        device = "cpu"
    log(f"加载 {model_dir}（device={device}）")
    _tokenizer = AutoTokenizer.from_pretrained(model_dir)
    _model = AutoModelForSequenceClassification.from_pretrained(
        model_dir, torch_dtype=torch.float16)
    _model.to(device).eval()
    log("模型就绪")


def score(query: str, documents: list[str], batch_size: int = 8) -> list[float]:
    torch = _torch
    device = next(_model.parameters()).device
    scores: list[float] = []
    with _lock:
        for start in range(0, len(documents), batch_size):
            batch = documents[start:start + batch_size]
            enc = _tokenizer([query] * len(batch), batch, padding=True, truncation=True,
                             max_length=_max_length, return_tensors="pt")
            enc = {k: v.to(device) for k, v in enc.items()}
            with torch.inference_mode():
                logits = _model(**enc).logits.view(-1).float()
            scores.extend(logits.cpu().tolist())
    return scores


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalRerank/1.0"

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
        self._send(200, {"status": "ok", "model": "bge-reranker-large"})

    def do_POST(self):  # noqa: N802
        if not self.path.rstrip("/").endswith("/rerank"):
            self._send(404, {"error": {"message": "not found"}})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            query = payload.get("query") or ""
            documents = [str(d) for d in (payload.get("documents") or [])]
        except Exception as exc:
            self._send(400, {"error": {"message": f"bad json: {exc}"}})
            return
        if not query or not documents:
            self._send(400, {"error": {"message": "query/documents 不能为空"}})
            return

        started = time.time()
        try:
            scores = score(query, documents)
        except Exception as exc:
            log(f"重排失败：{exc}")
            self._send(500, {"error": {"message": str(exc)}})
            return

        order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        top_n = payload.get("top_n")
        if isinstance(top_n, int) and top_n > 0:
            order = order[:top_n]
        self._send(200, {
            "model": "bge-reranker-large",
            "output": {"results": [{"index": i, "relevance_score": scores[i]} for i in order]},
            "usage": {"total_tokens": sum(len(d) for d in documents)},
        })
        if len(documents) > 8:
            log(f"重排 {len(documents)} 条 / {time.time() - started:.2f}s")


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 bge-reranker-large 精排服务")
    parser.add_argument("--model-dir", default=DEFAULT_MODEL)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--max-length", type=int, default=512)
    args = parser.parse_args()

    global _max_length
    _max_length = args.max_length
    load(args.model_dir, args.device)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log(f"监听 http://{args.host}:{args.port}/rerank")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("收到中断，退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
