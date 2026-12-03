"""用本地 bge-m3（GPU）给 chunks.jsonl 生成向量，产物格式与 embed_chunks.py 完全一致。

为什么要有这个脚本：DashScope 的 text-embedding-v4 免费额度已经用光，每加一点数据
都要重新掏钱；本地 bge-m3 同样是 1024 维，显卡是 RTX 4060（8G），跑 7.5 万块预计十几分钟，
而且以后增量入库不再产生费用。

它与 `scripts/embed_chunks.py` 的产物契约相同：
- ``vectors.f32``：float32 行主序，第 i 行对应 ``ids.jsonl`` 第 i 行
- ``ids.jsonl``：每行 ``{"chunk_id":..., "doc_id":..., "row": i, ...}``
- ``embed_state.json``：``{"rows":..., "dim":1024, "model":"bge-m3", ...}``
所以 ``retrieve/vector.py``、``scripts/import_milvus.py``、``scripts/eval_retrieval.py``、
``scripts/ask.py`` 都不用改。

用法::

    # 用 conda 里带 torch 的解释器（不是 $py）
    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'

    # 先测速（只跑 2000 块）
    & $py scripts\\embed_local.py --limit 2000 --out-dir data\\vectors_bgem3_probe

    # 全量（约 75k 块）
    & $py scripts\\embed_local.py --out-dir data\\vectors_bgem3
"""

from __future__ import annotations

import argparse
import array
import json
import os
import sys
import time

DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "models", "bge-m3")
DEFAULT_INPUT = os.path.join("data", "chunks.jsonl")


def build_input_text(record: dict, with_path: bool) -> str:
    """与 embed_chunks.py 完全一致：标题 + 小节路径 + 正文。"""
    title = record.get("title") or ""
    path = record.get("heading_text") or ""
    body = record.get("text") or ""
    if not with_path:
        return body
    head = title if not path else f"{title} > {path}"
    return f"{head}\n{body}"


def load_state(path: str) -> dict:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def save_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 bge-m3 向量化（GPU）")
    parser.add_argument("--model-dir", default=DEFAULT_MODEL)
    parser.add_argument("--input", default=DEFAULT_INPUT)
    parser.add_argument("--out-dir", default=os.path.join("data", "vectors"))
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--max-length", type=int, default=512,
                        help="token 截断长度；chunk 最多 1250 字，512 token 够用且更省显存")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--no-path", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"找不到 {args.input}，先跑 scripts/chunk_dataset.py")
        return 1
    if not os.path.isdir(args.model_dir):
        print(f"找不到模型目录 {args.model_dir}")
        return 1

    records = []
    with open(args.input, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
            if args.limit and len(records) >= args.limit:
                break
    total = len(records)

    if args.dry_run:
        for record in records[:3]:
            text = build_input_text(record, not args.no_path)
            print("=" * 70)
            print(record["chunk_id"], f"({len(text)} 字)")
            print("-" * 70)
            print(text[:400])
        print(f"\ndry-run：共 {total} 块，未加载模型。")
        return 0

    os.makedirs(args.out_dir, exist_ok=True)
    vectors_path = os.path.join(args.out_dir, "vectors.f32")
    ids_path = os.path.join(args.out_dir, "ids.jsonl")
    state_path = os.path.join(args.out_dir, "embed_state.json")

    state = {} if args.restart else load_state(state_path)
    done_rows = int(state.get("rows", 0))
    dim = int(state.get("dim", 1024)) or 1024
    if done_rows > total:
        log(f"state 说已完成 {done_rows} 行，比输入 {total} 块还多；用 --restart 重来")
        return 1

    # 断电保护：把向量文件裁回 state 记录的行数，避免半批写入导致行号错位
    if done_rows and os.path.exists(vectors_path):
        expected = done_rows * dim * 4
        size = os.path.getsize(vectors_path)
        if size > expected:
            with open(vectors_path, "r+b") as fh:
                fh.truncate(expected)
            log(f"vectors.f32 比 state 多出行，已裁回 {done_rows} 行")
    if done_rows and os.path.exists(ids_path):
        with open(ids_path, encoding="utf-8") as fh:
            kept = [line for i, line in enumerate(fh) if i < done_rows]
        with open(ids_path, "w", encoding="utf-8") as fh:
            fh.writelines(kept)

    if done_rows:
        log(f"断点续跑：已完成 {done_rows} / {total} 块")
    if done_rows >= total:
        log("全部已完成，无需再跑")
        return 0

    import torch
    from transformers import AutoModel, AutoTokenizer

    device = args.device
    if device.startswith("cuda") and not torch.cuda.is_available():
        log("CUDA 不可用，退回 CPU（会很慢）")
        device = "cpu"

    t0 = time.time()
    log(f"加载 bge-m3：{args.model_dir}（device={device}）")
    tokenizer = AutoTokenizer.from_pretrained(args.model_dir, use_fast=True)
    model = AutoModel.from_pretrained(args.model_dir, torch_dtype=torch.float16)
    model.to(device).eval()
    log(f"模型就绪，用时 {time.time() - t0:.1f} 秒；"
        f"显存 {torch.cuda.memory_allocated() / 2**20:.0f} MB" if device.startswith("cuda")
        else "模型就绪")

    todo = records[done_rows:]
    vec_file = open(vectors_path, "ab")
    ids_file = open(ids_path, "a", encoding="utf-8")

    written = done_rows
    started = time.time()
    batch_size = max(1, args.batch_size)
    for start in range(0, len(todo), batch_size):
        batch = todo[start:start + batch_size]
        texts = [build_input_text(r, not args.no_path) for r in batch]
        enc = tokenizer(texts, padding=True, truncation=True,
                        max_length=args.max_length, return_tensors="pt")
        enc = {k: v.to(device) for k, v in enc.items()}
        with torch.inference_mode():
            out = model(**enc).last_hidden_state[:, 0]  # CLS pooling，与 bge-m3 官方一致
            out = torch.nn.functional.normalize(out, p=2, dim=1)
        arr = array.array("f")
        arr.frombytes(out.float().cpu().numpy().astype("float32").tobytes())
        vec_file.write(arr.tobytes())
        vec_file.flush()
        for offset, record in enumerate(batch):
            row = {"row": written + offset, "chunk_id": record["chunk_id"],
                   "doc_id": record.get("doc_id", ""), "doc_type": record.get("doc_type", ""),
                   "title": record.get("title", ""), "heading_text": record.get("heading_text", ""),
                   "url": record.get("url", ""), "char_count": record.get("char_count", 0)}
            ids_file.write(json.dumps(row, ensure_ascii=False) + "\n")
        ids_file.flush()
        written += len(batch)
        state = {"rows": written, "dim": int(out.shape[1]), "model": "bge-m3",
                 "base_url": "local", "with_path": not args.no_path,
                 "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        save_state(state_path, state)
        if (start // batch_size) % 20 == 0 or written >= total:
            elapsed = max(time.time() - started, 0.001)
            speed = (written - done_rows) / elapsed
            remain = (total - written) / speed if speed > 0 else 0
            log(f"{written}/{total}  {speed:.1f} 块/秒  预计剩余 {remain / 60:.1f} 分钟")

    vec_file.close()
    ids_file.close()
    log(f"完成：{written} 块，{written - done_rows} 块本次生成，"
        f"耗时 {(time.time() - started) / 60:.1f} 分钟 → {vectors_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
