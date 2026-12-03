"""从语料反向造 FQA 问答对（DeepSeek 生成，答案只依据片段）。

输入：data/chunks.jsonl（或任意带 text/doc_id/chunk_id/doc_type/title/url 的 JSONL）
输出：data/fqa.jsonl，每行一条
    {"fqa_id", "question", "answer", "doc_id", "chunk_id", "doc_type",
     "title", "heading_text", "url", "char_count", "created_at"}

用法：
    $env:DEEPSEEK_API_KEY = 'sk-...'
    $py scripts\\gen_fqa.py --limit 3000 --per-chunk 3 --workers 4
    $py scripts\\gen_fqa.py --limit 3000 --dry-run     # 只看抽样分布
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from base.config import config  # noqa: E402
from base.logger import setup_logger  # noqa: E402
from llm.chat import ChatClient, ChatError  # noqa: E402

LOG_FILE = os.path.join(config.LOG_DIR, "gen_fqa.log")
logger = setup_logger(logger_file=LOG_FILE)

PROMPT = """你是 Minecraft（我的世界）玩家社区的问答编辑。下面是一段来自 Minecraft 百科/wiki 的资料片段。
请基于这段资料，写出 {n} 个真实玩家会问的**中文**问题，并给出只依据这段资料的答案。

要求：
1. 问题要自然、具体，像玩家在论坛里提问，不超过 30 个字；不要出现"这段资料""本文"这类元表述。
2. 答案 1–4 句，直接使用片段里的关键信息（数字、机制、配方、限制条件），不要引入片段之外的知识。
3. 问题之间不要重复，要覆盖片段里不同的信息点。
4. 如果片段信息太少、写不出 {n} 个问题，就少写几个；一个都写不出就返回 []。

只输出 JSON 数组，不要解释，格式：
[{{"question": "……", "answer": "……"}}]

资料片段：
---
{chunk}
---
"""

RE_JSON_ARRAY = re.compile(r"\[.*\]", re.S)


def parse_pairs(text: str) -> list[dict]:
    """从模型输出里抠出 JSON 数组，容错。"""
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    match = RE_JSON_ARRAY.search(raw)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        if 6 <= len(question) <= 60 and 10 <= len(answer) <= 600:
            out.append({"question": question, "answer": answer})
    return out


def load_chunks(path: str, limit: int, min_chars: int, per_type: dict[str, int] | None = None) -> list[dict]:
    """按 doc_type 分层抽样，避免全被 wiki 长条目占满。"""
    buckets: dict[str, list[dict]] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            text = (row.get("text") or "").strip()
            if len(text) < min_chars:
                continue
            buckets.setdefault(row.get("doc_type") or "unknown", []).append(row)

    total = sum(len(v) for v in buckets.values())
    if not total:
        return []
    # 各类型按平方根权重分配名额：长尾类型也能进来，但不像均匀分布那样被小类淹没
    weights = {k: len(v) ** 0.5 for k, v in buckets.items()}
    weight_sum = sum(weights.values())
    picked: list[dict] = []
    for doc_type, rows in buckets.items():
        quota = int(round(limit * weights[doc_type] / weight_sum))
        quota = min(quota, len(rows))
        picked.extend(random.sample(rows, quota))
    random.shuffle(picked)
    logger.info(
        "抽样：%d 块，限制 %d，类型分布 %s",
        len(picked), limit,
        {k: sum(1 for r in picked if (r.get("doc_type") or "unknown") == k) for k in buckets},
    )
    return picked[:limit]


def build_chunk_text(row: dict, max_chars: int) -> str:
    title = row.get("title") or ""
    heading = row.get("heading_text") or ""
    text = (row.get("text") or "").strip()
    body = text[:max_chars]
    head = f"{title}" + (f" › {heading}" if heading else "")
    return f"{head}\n{body}"


def generate_for_chunk(client: ChatClient, row: dict, per_chunk: int, max_chars: int) -> list[dict]:
    chunk = build_chunk_text(row, max_chars)
    prompt = PROMPT.format(n=per_chunk, chunk=chunk)
    reply = client.chat([
        {"role": "system", "content": "你只输出 JSON，不写解释。"},
        {"role": "user", "content": prompt},
    ], temperature=0.4, max_tokens=900)
    pairs = parse_pairs(reply["text"])
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    out = []
    for index, pair in enumerate(pairs):
        out.append({
            "fqa_id": f"{row.get('chunk_id')}#{index}",
            "question": pair["question"],
            "answer": pair["answer"],
            "doc_id": row.get("doc_id", ""),
            "chunk_id": row.get("chunk_id", ""),
            "doc_type": row.get("doc_type", ""),
            "title": row.get("title", ""),
            "heading_text": row.get("heading_text", ""),
            "url": row.get("url", ""),
            "char_count": len(pair["answer"]),
            "created_at": now,
        })
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从语料反向造 FQA 问答对")
    parser.add_argument("--chunks", default=os.path.join(PROJECT_ROOT, "data", "chunks.jsonl"))
    parser.add_argument("--out", default=os.path.join(PROJECT_ROOT, "data", "fqa.jsonl"))
    parser.add_argument("--limit", type=int, default=2000, help="抽多少个块")
    parser.add_argument("--per-chunk", type=int, default=3, help="每块生成几个问题")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--min-chars", type=int, default=200, help="片段至少多少字才用")
    parser.add_argument("--max-chunk-chars", type=int, default=1400)
    parser.add_argument("--seed", type=int, default=20261111)
    parser.add_argument("--provider", default="deepseek")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--resume", action="store_true", help="跳过已经生成过 fqa 的 chunk_id")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    random.seed(args.seed)
    rows = load_chunks(args.chunks, args.limit, args.min_chars)
    if not rows:
        logger.error("没有可用片段：%s", args.chunks)
        return 1

    done_chunks: set[str] = set()
    seen_questions: set[str] = set()
    if args.resume and os.path.exists(args.out):
        with open(args.out, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                done_chunks.add(row.get("chunk_id", ""))
                seen_questions.add(re.sub(r"\s+", "", row.get("question", "")).lower())
        rows = [r for r in rows if r.get("chunk_id") not in done_chunks]
        logger.info("续跑：已完成 %d 块，本轮处理 %d 块", len(done_chunks), len(rows))

    if args.dry_run:
        for row in rows[:10]:
            logger.info("样例：%s | %s", row.get("doc_type"), (row.get("title") or "")[:40])
        logger.info("dry-run：%d 块 × %d 问 = 约 %d 条", len(rows), args.per_chunk,
                    len(rows) * args.per_chunk)
        return 0

    client = ChatClient(provider=args.provider, api_key=args.api_key, model=args.model,
                        temperature=0.4, timeout=120, retries=4)
    lock = threading.Lock()
    stats = {"chunks": 0, "pairs": 0, "empty": 0, "errors": 0, "dup": 0}
    started = time.time()
    mode = "a" if (args.resume and os.path.exists(args.out)) else "w"

    def work(row: dict) -> list[dict]:
        return generate_for_chunk(client, row, args.per_chunk, args.max_chunk_chars)

    with open(args.out, mode, encoding="utf-8") as out, ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(work, row): row for row in rows}
        for index, future in enumerate(futures, 1):
            row = futures[future]
            try:
                pairs = future.result()
            except ChatError as exc:
                with lock:
                    stats["errors"] += 1
                logger.warning("生成失败（%s）：%s", row.get("chunk_id"), exc)
                continue
            except Exception as exc:  # noqa: BLE001 - 单块失败不影响整体
                with lock:
                    stats["errors"] += 1
                logger.warning("生成异常（%s）：%s", row.get("chunk_id"), exc)
                continue

            written = 0
            with lock:
                if not pairs:
                    stats["empty"] += 1
                for pair in pairs:
                    key = re.sub(r"\s+", "", pair["question"]).lower()
                    if key in seen_questions:
                        stats["dup"] += 1
                        continue
                    seen_questions.add(key)
                    out.write(json.dumps(pair, ensure_ascii=False) + "\n")
                    written += 1
                out.flush()
                stats["chunks"] += 1
                stats["pairs"] += written

            if index % 25 == 0:
                elapsed = time.time() - started
                rate = index / elapsed * 60 if elapsed else 0
                left = (len(futures) - index) / max(rate, 1e-6)
                logger.info(
                    "进度：%d/%d 块，%d 条问答，失败 %d，%.0f 块/分钟，预计剩 %.0f 分钟",
                    index, len(futures), stats["pairs"], stats["errors"], rate, left,
                )

    elapsed = time.time() - started
    logger.info(
        "生成完成：处理 %d 块，写出 %d 条问答（空 %d / 重复 %d / 失败 %d），耗时 %.1f 分钟",
        stats["chunks"], stats["pairs"], stats["empty"], stats["dup"], stats["errors"], elapsed / 60,
    )
    logger.info("输出：%s", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
