"""用 bge-m3 的稀疏头导出"学习到的词权重"（BGE-M3 的 sparse / lexical 那一半）。

参考模板里是"稠密 + 稀疏双向量"，稀疏那半负责精确术语匹配（命令名、物品 ID、模组专名），
稠密那半负责语义。我们现在用 FTS5 trigram 顶替稀疏，问题是 trigram 不认识词边界，
"红石中继器"和"红石比较器"共享大量 trigram；bge-m3 的稀疏权重是按 token 学的，会更准。

做法（BGE-M3 论文里的 WET = weighted token embedding）：

1. bge-m3 编码，取最后一层 token 隐状态 ``h[i]``（1024 维）；
2. 过一个从 ``models/bge-m3/sparse_linear.pt`` 载入的线性层得到标量权重 ``w[i] = W·h[i]``；
3. ReLU 截断负值，同一个 token 出现多次取最大值，丢掉权重 < ``--min-weight`` 的 token。

产物是一个倒排表（sqlite），检索时按 token 查候选、累加 ``w_q * w_d``：

    data/sparse.sqlite3
      postings(token_id INTEGER, chunk_id TEXT, weight REAL)   -- 索引在 token_id 上
      meta(key TEXT PRIMARY KEY, value TEXT)                    -- model/dim/rows/min_weight

用法：

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py scripts\\embed_sparse.py --batch-size 32            # 全量（约 25~30 分钟，4060 上）
    & $py scripts\\embed_sparse.py --limit 2000 --dry-run     # 先看每条产出多少 token
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections import defaultdict

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

DEFAULT_MODEL = os.path.join(PROJECT_ROOT, "models", "bge-m3")
DEFAULT_CHUNKS = os.path.join(PROJECT_ROOT, "data", "chunks.jsonl")
DEFAULT_DB = os.path.join(PROJECT_ROOT, "data", "sparse.sqlite3")

SCHEMA = """
CREATE TABLE IF NOT EXISTS postings (
    token_id INTEGER NOT NULL,
    chunk_id TEXT NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (token_id, chunk_id)
);
CREATE INDEX IF NOT EXISTS idx_postings_token ON postings(token_id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def build_text(record: dict, max_chars: int = 700) -> str:
    """和稠密那路保持一致：标题 + 小节 + 正文（截断，稀疏权重只看前几百字足够）。"""
    title = record.get("title") or ""
    heading = " › ".join(record.get("heading_path") or []) or record.get("heading_text") or ""
    body = (record.get("text") or "").strip()
    head = f"{title} › {heading}" if heading else title
    text = f"{head}\n{body}" if head else body
    return text[:max_chars]


class SparseEncoder:
    def __init__(self, model_dir: str, device: str = "", max_len: int = 512) -> None:
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.torch = torch
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.tokenizer = AutoTokenizer.from_pretrained(model_dir)
        # fp16 加载：8 GB 的 4060 上还要和 8100/8101/8102 三个常驻服务抢显存，
        # fp32 一次 16×512 的前向就 OOM（实测 `Tried to allocate 244.00 MiB ... 8.00 GiB`）
        self.dtype = torch.float16 if self.device == "cuda" else torch.float32
        self.model = AutoModel.from_pretrained(model_dir, torch_dtype=self.dtype)
        self.model.eval().to(self.device)
        self.max_len = max_len

        # sparse_linear.pt 是 bge-m3 官方仓库里的稀疏头（1×1024 的线性层）
        sparse_path = os.path.join(model_dir, "sparse_linear.pt")
        if not os.path.exists(sparse_path):
            raise SystemExit(f"找不到稀疏头：{sparse_path}")
        state = torch.load(sparse_path, map_location="cpu")
        weight = state.get("weight") if isinstance(state, dict) else state
        if weight is None:
            raise SystemExit(f"sparse_linear.pt 结构不认识：{list(state)[:5]}")
        # sparse_linear.pt 里存的是 fp16（官方仓库按 half 保存），这里统一成模型精度；
        # 不转的话会报 "expected mat1 and mat2 to have the same dtype"
        self.sparse_weight = weight.to(device=self.device, dtype=self.dtype).reshape(1, -1)

    def encode(self, texts: list[str], min_weight: float = 0.01, max_tokens: int = 128) -> list[dict[int, float]]:
        """返回每条文本的 {token_id: 权重}，已按权重降序截到 ``max_tokens`` 个。"""
        torch = self.torch
        batch = self.tokenizer(
            texts, padding=True, truncation=True, max_length=self.max_len, return_tensors="pt"
        )
        batch = {k: v.to(self.device) for k, v in batch.items()}
        with torch.no_grad():
            hidden = self.model(**batch).last_hidden_state  # (B, L, 1024)
            logits = torch.matmul(hidden, self.sparse_weight.T).squeeze(-1)  # (B, L)
            weights = torch.relu(logits).float()

        out: list[dict[int, float]] = []
        input_ids = batch["input_ids"].tolist()
        mask = batch["attention_mask"].tolist()
        weights = weights.cpu().tolist()
        for ids, msk, ws in zip(input_ids, mask, weights):
            best: dict[int, float] = {}
            for token_id, keep, weight in zip(ids, msk, ws):
                if not keep or weight < min_weight:
                    continue
                if weight > best.get(token_id, 0.0):
                    best[token_id] = float(weight)
            if len(best) > max_tokens:
                top = sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:max_tokens]
                best = dict(top)
            out.append(best)
        return out


def main() -> int:
    parser = argparse.ArgumentParser(description="bge-m3 稀疏向量（倒排表）导出")
    parser.add_argument("--chunks", default=DEFAULT_CHUNKS)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--max-len", type=int, default=512)
    parser.add_argument("--min-weight", type=float, default=0.01)
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--device", default="")
    parser.add_argument("--restart", action="store_true", help="丢掉已有倒排表，从头写")
    parser.add_argument("--dry-run", action="store_true", help="只打印样例，不写库")
    args = parser.parse_args()

    if args.restart and os.path.exists(args.db):
        os.remove(args.db)

    records: list[dict] = []
    with open(args.chunks, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
            if args.limit and len(records) >= args.limit:
                break
    if not records:
        print("没有可处理的块")
        return 1

    encoder = SparseEncoder(args.model, device=args.device, max_len=args.max_len)
    print(f"模型 {args.model} 设备 {encoder.device}，待处理 {len(records)} 块")

    conn = None
    if not args.dry_run:
        conn = sqlite3.connect(args.db)
        conn.executescript(SCHEMA)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", ("model", os.path.basename(args.model)))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", ("updated_at", time.strftime("%Y-%m-%dT%H:%M:%S")))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", ("min_weight", str(args.min_weight)))
        conn.commit()

    started = time.time()
    done = 0
    token_total = 0
    for start in range(0, len(records), args.batch_size):
        batch = records[start : start + args.batch_size]
        texts = [build_text(r) for r in batch]
        sparse_list = encoder.encode(texts, min_weight=args.min_weight, max_tokens=args.max_tokens)
        if args.dry_run:
            for record, sparse in zip(batch[:2], sparse_list[:2]):
                preview = list(sparse.items())[:8]
                print(f"  {record['chunk_id']}: {len(sparse)} tokens，样例 {preview}")
        else:
            rows = []
            for record, sparse in zip(batch, sparse_list):
                chunk_id = record["chunk_id"]
                token_total += len(sparse)
                for token_id, weight in sparse.items():
                    rows.append((int(token_id), chunk_id, weight))
            conn.executemany("INSERT OR REPLACE INTO postings(token_id, chunk_id, weight) VALUES (?, ?, ?)", rows)
            conn.commit()
        done += len(batch)
        if done % (args.batch_size * 10) == 0 or done == len(records):
            elapsed = time.time() - started
            rate = done / elapsed if elapsed else 0
            eta = (len(records) - done) / rate / 60 if rate else 0
            print(f"进度 {done}/{len(records)}（{rate:.1f} 块/秒，剩余约 {eta:.1f} 分钟，平均 {token_total / max(done, 1):.0f} token/块）")

    if conn is not None:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", ("rows", str(done)))
        conn.commit()
        conn.execute("ANALYZE")
        conn.close()
        size_mb = os.path.getsize(args.db) / 1024 / 1024
        print(f"完成：{done} 块，{size_mb:.1f} MB，耗时 {(time.time() - started) / 60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
