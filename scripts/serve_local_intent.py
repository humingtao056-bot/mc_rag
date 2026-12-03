"""把微调好的意图分类器包成一个 HTTP 服务（给主工程用）。

意图分类要 torch，所以单独起一个常驻进程：模型加载一次、显存占住，问答进程按需 HTTP 调用。::

    POST /intent  {"text": "红石中继器怎么调延迟"}
    → {"label": 1, "label_name": "professional", "score": 0.9987, "ms": 3.1}

    GET /health   → {"ok": true, "model": "...", "device": "cuda"}

用法::

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py scripts\\serve_local_intent.py --model-dir models\\intent_clf_mc --port 8102
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MODEL = os.path.join(PROJECT_ROOT, "models", "intent_clf_mc")

STATE: dict = {"model": None, "tokenizer": None, "torch": None, "device": "cpu"}


def load(model_dir: str) -> None:
    import torch
    from transformers import BertForSequenceClassification, BertTokenizerFast

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    tokenizer = BertTokenizerFast.from_pretrained(model_dir)
    model = BertForSequenceClassification.from_pretrained(model_dir).to(device).eval()
    STATE.update(model=model, tokenizer=tokenizer, torch=torch, device=str(device))
    print(f"意图分类器已加载：{model_dir}（device={device}）", flush=True)


def classify(text: str, max_len: int = 64) -> dict:
    torch = STATE["torch"]
    tokenizer = STATE["tokenizer"]
    model = STATE["model"]
    enc = tokenizer(text, truncation=True, max_length=max_len, return_tensors="pt")
    enc = {k: v.to(STATE["device"]) for k, v in enc.items()}
    with torch.no_grad():
        logits = model(**enc).logits[0]
        prob = torch.softmax(logits, dim=-1).cpu().tolist()
    label = int(max(range(len(prob)), key=lambda i: prob[i]))
    return {
        "label": label,
        "label_name": "professional" if label == 1 else "chitchat",
        "score": round(float(prob[label]), 6),
        "probs": [round(float(p), 6) for p in prob],
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    max_len = 64

    def log_message(self, fmt, *args):  # noqa: A003 - 静默
        pass

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/health"):
            self._send(200, {"ok": STATE["model"] is not None,
                             "model": os.path.basename(str(STATE.get("model_dir", ""))),
                             "device": STATE["device"]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self.path.startswith("/intent"):
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, json.JSONDecodeError) as exc:
            self._send(400, {"error": f"bad request: {exc}"})
            return
        texts = data.get("texts")
        if not texts:
            text = (data.get("text") or "").strip()
            if not text:
                self._send(400, {"error": "text 为空"})
                return
            started = time.time()
            result = classify(text, self.max_len)
            result["ms"] = round((time.time() - started) * 1000, 2)
            self._send(200, result)
            return
        started = time.time()
        results = [classify(str(t), self.max_len) for t in texts]
        self._send(200, {"results": results, "ms": round((time.time() - started) * 1000, 2)})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="意图分类器 HTTP 服务")
    parser.add_argument("--model-dir", default=DEFAULT_MODEL)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8102)
    parser.add_argument("--max-len", type=int, default=64)
    args = parser.parse_args(argv)

    if not os.path.isdir(args.model_dir):
        print(f"模型目录不存在：{args.model_dir}（先跑 scripts/train_intent.py）")
        return 1
    load(args.model_dir)
    STATE["model_dir"] = args.model_dir
    Handler.max_len = args.max_len
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"监听 http://{args.host}:{args.port}/intent", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("退出")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
