"""本地 bge-m3 的 OpenAI 兼容 embedding 服务（GPU）。

目的：让现有代码（`embed.client.EmbeddingClient`、`scripts/eval_retrieval.py`、
`scripts/ask.py`）**一行不改**就能用本地模型——它们只认 `/v1/embeddings` 这个接口。

用法::

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py -X utf8 scripts\\serve_local_embed.py --port 8100

    # 另一个终端
    $py scripts\\ask.py "红石中继器怎么调延迟" `
        --embed-base-url http://127.0.0.1:8100/v1 --embed-model bge-m3 --embed-key local

接口与 OpenAI 一致：POST /v1/embeddings，body 形如
``{"input": ["文本1", "文本2"], "model": "bge-m3"}``，
返回 ``{"data": [{"index": 0, "embedding": [...], "object": "embedding"}], "model": "bge-m3"}``。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "models", "bge-m3")

_model = None
_tokenizer = None
_torch = None
_sparse_weight = None
_lock = threading.Lock()
_max_length = 512


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load(model_dir: str, device: str, with_sparse: bool = True) -> None:
    global _model, _tokenizer, _torch, _sparse_weight
    import torch
    from transformers import AutoModel, AutoTokenizer

    _torch = torch
    if device.startswith("cuda") and not torch.cuda.is_available():
        log("CUDA 不可用，使用 CPU")
        device = "cpu"
    log(f"加载 bge-m3：{model_dir}（device={device}）")
    _tokenizer = AutoTokenizer.from_pretrained(model_dir, use_fast=True)
    _model = AutoModel.from_pretrained(model_dir, torch_dtype=torch.float16)
    _model.to(device).eval()

    # 稀疏头（bge-m3 的 WET 那一半）：1×1024 的线性层，官方按 fp16 存
    sparse_path = os.path.join(model_dir, "sparse_linear.pt")
    if with_sparse and os.path.exists(sparse_path):
        state = torch.load(sparse_path, map_location="cpu")
        weight = state.get("weight") if isinstance(state, dict) else state
        _sparse_weight = weight.to(device=device, dtype=torch.float16).reshape(1, -1).contiguous()
        log("稀疏头已加载（/sparse 可用）")
    elif with_sparse:
        log("没有 sparse_linear.pt，/sparse 会返回 501")
    else:
        log("--no-sparse：只提供 /v1/embeddings")
    log("模型就绪")


def embed_texts(texts: list[str], batch_size: int = 32):
    """CLS pooling + L2 归一化，与 bge-m3 官方配置一致。"""
    torch = _torch
    device = next(_model.parameters()).device
    out_rows = []
    with _lock:
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            enc = _tokenizer(batch, padding=True, truncation=True,
                             max_length=_max_length, return_tensors="pt")
            enc = {k: v.to(device) for k, v in enc.items()}
            with torch.inference_mode():
                hidden = _model(**enc).last_hidden_state[:, 0]
                hidden = torch.nn.functional.normalize(hidden, p=2, dim=1)
            out_rows.extend(hidden.float().cpu().numpy().astype("float32").tolist())
    return out_rows


def sparse_weights(texts: list[str], batch_size: int = 32,
                   min_weight: float = 0.01, max_tokens: int = 128) -> list[dict[int, float]]:
    """bge-m3 稀疏权重：token 隐状态 → 线性层 → ReLU → 同 token 取最大。

    返回 ``[{token_id: weight}]``，只保留前 ``max_tokens`` 个（够用且省传输）。
    """
    torch = _torch
    if _sparse_weight is None:
        raise RuntimeError("没有加载稀疏头（models/bge-m3/sparse_linear.pt 缺失）")
    device = next(_model.parameters()).device
    out: list[dict[int, float]] = []
    with _lock:
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            enc = _tokenizer(batch, padding=True, truncation=True,
                             max_length=_max_length, return_tensors="pt")
            enc = {k: v.to(device) for k, v in enc.items()}
            with torch.inference_mode():
                hidden = _model(**enc).last_hidden_state
                weights = torch.relu(torch.matmul(hidden, _sparse_weight.T).squeeze(-1)).float()
            for ids, mask, ws in zip(enc["input_ids"].tolist(), enc["attention_mask"].tolist(),
                                     weights.cpu().tolist()):
                best: dict[int, float] = {}
                for token_id, keep, weight in zip(ids, mask, ws):
                    if not keep or weight < min_weight:
                        continue
                    if weight > best.get(token_id, 0.0):
                        best[token_id] = round(float(weight), 5)
                if len(best) > max_tokens:
                    best = dict(sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:max_tokens])
                out.append(best)
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalEmbed/1.0"
    def log_message(self, fmt, *args):  # 安静一点，只打错误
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
            self._send(200, {"object": "list", "data": [{"id": "bge-m3", "object": "model"}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):  # noqa: N802
        path = self.path.rstrip("/")
        if path.endswith("/sparse"):
            self._handle_sparse()
            return
        if not path.endswith("/embeddings"):
            self._send(404, {"error": {"message": "not found"}})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception as exc:
            self._send(400, {"error": {"message": f"bad json: {exc}"}})
            return

        raw = payload.get("input")
        if isinstance(raw, str):
            texts = [raw]
        elif isinstance(raw, list):
            texts = [str(x) for x in raw]
        else:
            self._send(400, {"error": {"message": "input must be string or list"}})
            return
        if not texts:
            self._send(400, {"error": {"message": "input is empty"}})
            return

        started = time.time()
        try:
            vectors = embed_texts(texts)
        except Exception as exc:  # 让客户端看到明确错误，而不是连接被重置
            log(f"embedding 失败：{exc}")
            self._send(500, {"error": {"message": str(exc)}})
            return

        tokens = sum(len(t) for t in texts)
        self._send(200, {
            "object": "list",
            "model": payload.get("model") or "bge-m3",
            "data": [{"object": "embedding", "index": i, "embedding": vec}
                     for i, vec in enumerate(vectors)],
            "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
        })
        if len(texts) > 8:
            log(f"{len(texts)} 条 / {time.time() - started:.2f}s")

    def _handle_sparse(self) -> None:
        """POST /sparse {"input": ["文本"]} → {"data": [{"index":0, "weights": {"123": 0.4}}]}"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception as exc:
            self._send(400, {"error": {"message": f"bad json: {exc}"}})
            return
        raw = payload.get("input")
        texts = [raw] if isinstance(raw, str) else [str(x) for x in raw] if isinstance(raw, list) else None
        if not texts:
            self._send(400, {"error": {"message": "input must be string or list"}})
            return
        started = time.time()
        try:
            min_weight = float(payload.get("min_weight", 0.001))
            max_tokens = int(payload.get("max_tokens", 128))
            rows = sparse_weights(texts, min_weight=min_weight, max_tokens=max_tokens)
        except RuntimeError as exc:
            self._send(501, {"error": {"message": str(exc)}})
            return
        except Exception as exc:  # noqa: BLE001
            log(f"稀疏权重失败：{exc}")
            self._send(500, {"error": {"message": str(exc)}})
            return
        self._send(200, {
            "model": "bge-m3",
            "data": [{"index": i, "weights": {str(k): v for k, v in row.items()}}
                     for i, row in enumerate(rows)],
            "elapsed_ms": int((time.time() - started) * 1000),
        })


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 bge-m3 OpenAI 兼容 embedding 服务")
    parser.add_argument("--model-dir", default=DEFAULT_MODEL)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--max-length", type=int, default=512)
    parser.add_argument("--no-sparse", action="store_true",
                        help="不加载稀疏头（GPU 上已经跑着别的 bge-m3 时用，避免两份模型抢显存）")
    args = parser.parse_args()

    global _max_length
    _max_length = args.max_length
    load(args.model_dir, args.device, with_sparse=not args.no_sparse)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log(f"监听 http://{args.host}:{args.port}/v1/embeddings")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("收到中断，退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
