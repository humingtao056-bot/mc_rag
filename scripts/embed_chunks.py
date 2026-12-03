"""把 chunks.jsonl 向量化，落地成 float32 二进制 + 顺序清单。

产出（默认在 ``data/vectors``）：

- ``vectors.f32``：行主序 float32，第 i 行对应 ``ids.jsonl`` 第 i 行；
- ``ids.jsonl``：每行 ``{"chunk_id":..., "doc_id":..., "row": i}``；
- ``embed_state.json``：已完成的块数、维度、模型名，用于断点续跑。

用法::

    # 先看看要发给模型的实际文本（不联网、不花钱）
    python scripts/embed_chunks.py --dry-run

    # 正式向量化（OpenAI 兼容接口，阿里百炼 / 硅基流动 / Ollama 都行）
    set MC_RAG_EMBED_KEY=sk-xxx
    python scripts/embed_chunks.py --base-url https://dashscope.aliyuncs.com/compatible-mode/v1 ^
        --model text-embedding-v4 --batch-size 10

    # 中断后接着跑
    python scripts/embed_chunks.py --base-url ... --model ...
"""

from __future__ import annotations

import argparse
import array
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402
from embed.client import EmbeddingClient, EmbeddingError  # noqa: E402


def build_input_text(record: dict, with_path: bool) -> str:
    """拼出真正喂给 embedding 模型的文本：标题 + 小节路径 + 正文。"""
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


def main() -> int:
    parser = argparse.ArgumentParser(description="把 chunk 向量化")
    parser.add_argument("--input", default=os.path.join(config.DATA_DIR, "chunks.jsonl"))
    parser.add_argument("--out-dir", default=os.path.join(config.DATA_DIR, "vectors"))
    parser.add_argument(
        "--base-url",
        default=os.environ.get("MC_RAG_EMBED_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("MC_RAG_EMBED_KEY") or os.environ.get("DASHSCOPE_API_KEY", ""),
    )
    parser.add_argument(
        "--model", default=os.environ.get("MC_RAG_EMBED_MODEL") or "text-embedding-v4"
    )
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument(
        "--workers", type=int, default=1, help="并发请求数（DashScope 建议 4–8，不要超过 16）"
    )
    parser.add_argument("--delay", type=float, default=0.0, help="每次请求后额外等待（秒）")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个 chunk")
    parser.add_argument("--offset", type=int, default=0, help="从第 N 个 chunk 开始（默认按 state 续跑）")
    parser.add_argument("--no-path", action="store_true", help="不把标题/小节路径拼进输入文本")
    parser.add_argument("--dry-run", action="store_true", help="只打印输入样例，不调用接口")
    parser.add_argument("--restart", action="store_true", help="忽略已有 state，从头开始")
    args = parser.parse_args()

    logger = setup_logger()
    if not os.path.exists(args.input):
        logger.error("找不到 %s，先跑 scripts/chunk_dataset.py", args.input)
        return 1
    os.makedirs(args.out_dir, exist_ok=True)

    vectors_path = os.path.join(args.out_dir, "vectors.f32")
    ids_path = os.path.join(args.out_dir, "ids.jsonl")
    state_path = os.path.join(args.out_dir, "embed_state.json")

    if args.dry_run:
        shown = 0
        with open(args.input, encoding="utf-8") as fh:
            for line in fh:
                if shown >= 3:
                    break
                record = json.loads(line)
                text = build_input_text(record, not args.no_path)
                print("=" * 70)
                print(record["chunk_id"], f"({len(text)} 字)")
                print("-" * 70)
                print(text[:500])
                shown += 1
        print()
        print("dry-run 结束，没有调用任何接口。")
        return 0

    state = {} if args.restart else load_state(state_path)
    done_rows = int(state.get("rows", 0)) if not args.offset else args.offset
    dim = state.get("dim")

    if not args.base_url or not args.model:
        logger.error("缺少 --base-url / --model（或环境变量 MC_RAG_EMBED_URL / MC_RAG_EMBED_MODEL）")
        return 1

    client = EmbeddingClient(
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
        batch_size=args.batch_size,
        delay=args.delay,
    )
    try:
        probed = client.probe()
    except EmbeddingError as exc:
        logger.error("接口探测失败：%s", exc)
        return 1
    if dim and dim != probed:
        logger.error("维度与上次不一致：state=%s，接口=%s；换模型请加 --restart", dim, probed)
        return 1
    dim = probed
    logger.info("接口可用：模型 %s，维度 %d", args.model, dim)

    if args.restart:
        for path in (vectors_path, ids_path):
            if os.path.exists(path):
                os.remove(path)
        done_rows = 0

    # 断电/强杀时，最后一批可能已经写进文件但 state 还没落盘：
    # 续跑前把文件裁回 state 记录的行数，避免"多出来的半批"把后续行号整体错位。
    if done_rows and dim:
        expected_bytes = done_rows * dim * 4
        if os.path.exists(vectors_path) and os.path.getsize(vectors_path) > expected_bytes:
            with open(vectors_path, "r+b") as fh:
                fh.truncate(expected_bytes)
            logger.warning("vectors.f32 比 state 多出行，已裁回 %d 行", done_rows)
        if os.path.exists(ids_path):
            with open(ids_path, encoding="utf-8") as fh:
                lines = fh.readlines()
            if len(lines) > done_rows:
                with open(ids_path, "w", encoding="utf-8") as fh:
                    fh.writelines(lines[:done_rows])
                logger.warning("ids.jsonl 比 state 多出 %d 行，已裁回 %d 行", len(lines) - done_rows, done_rows)

    if not os.path.exists(vectors_path):
        done_rows = 0 if done_rows else 0

    started = time.time()
    processed = 0
    total_rows_estimate = done_rows + sum(1 for _ in open(args.input, encoding="utf-8"))

    def write_batch(records: list[dict], vectors: list[list[float]]) -> None:
        """按提交顺序落盘，保证 vectors.f32 第 i 行 == ids.jsonl 第 i 行。"""
        nonlocal processed
        with open(vectors_path, "ab") as vec_fh, open(ids_path, "a", encoding="utf-8") as id_fh:
            for record, vector in zip(records, vectors):
                array.array("f", vector).tofile(vec_fh)
                id_fh.write(
                    json.dumps(
                        {
                            "row": done_rows + processed,
                            "chunk_id": record["chunk_id"],
                            "doc_id": record["doc_id"],
                            "doc_type": record.get("doc_type", ""),
                            "title": record.get("title", ""),
                            "heading_text": record.get("heading_text", ""),
                            "url": record.get("url", ""),
                            "char_count": record.get("char_count", 0),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                processed += 1
        save_state(
            state_path,
            {
                "rows": done_rows + processed,
                "dim": dim,
                "model": args.model,
                "base_url": args.base_url,
                "with_path": not args.no_path,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            },
        )

    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    pending: deque = deque()
    executor = ThreadPoolExecutor(max_workers=max(1, args.workers))

    def drain(cap: int = 0) -> None:
        """写出最早提交的批次，直到堆积数不超过 cap（cap=0 表示全部写完）。"""
        while len(pending) > cap:
            records, future = pending[0]
            try:
                vectors = future.result()
            except EmbeddingError as exc:
                logger.error("向量化失败：%s", exc)
                save_state(
                    state_path,
                    {
                        "rows": done_rows + processed,
                        "dim": dim,
                        "model": args.model,
                        "base_url": args.base_url,
                        "with_path": not args.no_path,
                        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    },
                )
                logger.error("已保存 %d 行，可用同样命令续跑", done_rows + processed)
                raise
            pending.popleft()
            write_batch(records, vectors)
            if processed and processed % 2000 < len(records):
                elapsed = time.time() - started
                speed = processed / elapsed if elapsed else 0
                logger.info(
                    "进度：%d / %d 行，%.0f 行/分钟，已用 %.1f 分钟",
                    done_rows + processed,
                    total_rows_estimate,
                    speed * 60,
                    elapsed / 60,
                )

    skipped = 0
    buffer: list[dict] = []
    buffer_texts: list[str] = []
    max_pending = max(1, args.workers) * 3
    try:
        with open(args.input, encoding="utf-8") as fh:
            for line in fh:
                if skipped < done_rows:
                    skipped += 1
                    continue
                if args.limit and processed + sum(len(item[0]) for item in pending) >= args.limit:
                    break
                record = json.loads(line)
                buffer.append(record)
                buffer_texts.append(build_input_text(record, not args.no_path))
                if len(buffer) >= args.batch_size:
                    pending.append((list(buffer), executor.submit(client.embed, list(buffer_texts))))
                    buffer.clear()
                    buffer_texts.clear()
                    drain(cap=max_pending)
            if buffer:
                pending.append((list(buffer), executor.submit(client.embed, list(buffer_texts))))
            drain(cap=0)
    except EmbeddingError:
        executor.shutdown(wait=False, cancel_futures=True)
        return 1
    executor.shutdown(wait=True)

    elapsed = time.time() - started
    total_rows = done_rows + processed
    logger.info(
        "向量化完成：%d 行 × %d 维，耗时 %.1f 分钟，请求 %d 次，约 %d tokens",
        total_rows,
        dim,
        elapsed / 60,
        client.total_requests,
        client.total_tokens,
    )
    logger.info("输出：%s（%.1f MB）", vectors_path, os.path.getsize(vectors_path) / 1024 / 1024)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
