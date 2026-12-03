"""
    合并多来源语料：scripts/merge_datasets.py

    把 wiki / mcmod / modrinth 各目录下的 documents.jsonl 合成一个总文件，
    按 doc_id 与 content_sha256 双重去重，并打印各来源的条数与字数统计。

    用法：
        python scripts/merge_datasets.py
        python scripts/merge_datasets.py --out data\\dataset.jsonl --stats data\\dataset_stats.json
"""
import argparse
import glob
import hashlib
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acquire.markdown import RE_TABLE_SEP, _table_row
from base.logger import logger

MARKDOWN_TYPES = {"shader", "resourcepack", "modpack"}


def tidy_text(text, doc_type):
    """合并前的本地收尾：去掉空表格行，把 Markdown 表格归一成 `a | b`。

    不联网、只改文本：历史抓取时清洗器还没这两条规则，靠这一步补齐。
    """
    if not text:
        return text
    markdown = doc_type in MARKDOWN_TYPES
    out = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped and not stripped.strip(" |"):
            continue  # 只有竖线的空表格行
        if markdown and stripped.startswith("|"):
            if RE_TABLE_SEP.match(stripped):
                continue
            row = _table_row(stripped)
            if not row:
                continue
            out.append(row)
            continue
        out.append(line)
    return "\n".join(out)

DEFAULT_INPUTS = [
    ("wiki", "data/output/documents.jsonl"),
    ("wiki", "data/output_s0/documents.jsonl"),
    ("wiki", "data/output_s1/documents.jsonl"),
    ("wiki", "data/output_s2/documents.jsonl"),
    ("mcmod_class", "data/output_mcmod/s0/documents.jsonl"),
    ("mcmod_class", "data/output_mcmod/s1/documents.jsonl"),
    ("mcmod_class", "data/output_mcmod/s2/documents.jsonl"),
    ("mcmod_class", "data/output_mcmod/c0/documents.jsonl"),
    ("mcmod_post", "data/output_mcmod/s3/documents.jsonl"),
    ("mcmod_post", "data/output_mcmod/c1/documents.jsonl"),
    ("mcmod_item", "data/output_mcmod/i0/documents.jsonl"),
    ("mcmod_item", "data/output_mcmod/i1/documents.jsonl"),
    ("mcmod_item", "data/output_mcmod/i2/documents.jsonl"),
    ("modrinth_shader", "data/output_modrinth/documents.jsonl"),
    ("modrinth_rp", "data/output_modrinth_rp/documents.jsonl"),
]


def read_jsonl(path):
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                logger.warning("跳过损坏的 JSON 行：%s", path)


def collect(inputs):
    docs = []
    seen_ids = set()
    seen_sha = set()
    stats = {}
    dropped = {"doc_id": 0, "sha": 0, "missing": 0, "tidied": 0}

    for source, pattern in inputs:
        paths = sorted(glob.glob(pattern))
        if not paths:
            continue
        for path in paths:
            for record in read_jsonl(path):
                doc_id = record.get("doc_id")
                text = record.get("text") or ""
                if not doc_id or not text.strip():
                    dropped["missing"] += 1
                    continue
                if not record.get("doc_type"):
                    site = (record.get("site") or "").lower()
                    record["doc_type"] = "wiki" if "minecraft.wiki" in site else "mod"
                tidied = tidy_text(text, record["doc_type"])
                if tidied != text:
                    record["text"] = tidied
                    record["char_count"] = len(tidied)
                    record["content_sha256"] = hashlib.sha256(tidied.encode("utf-8")).hexdigest()
                    text = tidied
                    dropped["tidied"] += 1
                if doc_id in seen_ids:
                    dropped["doc_id"] += 1
                    continue
                sha = record.get("content_sha256")
                if sha and sha in seen_sha:
                    dropped["sha"] += 1
                    continue
                seen_ids.add(doc_id)
                if sha:
                    seen_sha.add(sha)

                bucket = stats.setdefault(source, {"count": 0, "chars": 0})
                bucket["count"] += 1
                bucket["chars"] += len(text)
                docs.append(record)

    return docs, stats, dropped


def summarize(docs, stats, dropped):
    chars = [len(doc.get("text") or "") for doc in docs]
    total_chars = sum(chars)
    lines = []
    lines.append("=" * 62)
    lines.append(f"合并完成：{len(docs)} 条，{total_chars} 字")
    if chars:
        lines.append(f"字数：最小 {min(chars)}，中位 {int(statistics.median(chars))}，最大 {max(chars)}，"
                     f"平均 {total_chars // max(len(chars), 1)}")
    lines.append(f"去重丢弃：doc_id {dropped['doc_id']}，内容重复 {dropped['sha']}，缺字段 {dropped['missing']}"
                 f"；文本收尾修正 {dropped.get('tidied', 0)} 条")
    lines.append("-" * 62)
    for source, bucket in sorted(stats.items()):
        avg = bucket["chars"] // max(bucket["count"], 1)
        lines.append(f"  {source:<18} {bucket['count']:>6} 条   {bucket['chars']:>9} 字   平均 {avg} 字")
    lines.append("-" * 62)
    doc_types = {}
    for doc in docs:
        key = doc.get("doc_type") or "?"
        doc_types[key] = doc_types.get(key, 0) + 1
    lines.append("  doc_type：" + "，".join(f"{key} {value}" for key, value in sorted(doc_types.items())))
    lines.append("=" * 62)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="合并多来源 JSONL 语料")
    parser.add_argument("--out", default=os.path.join("data", "dataset.jsonl"))
    parser.add_argument("--stats", default=os.path.join("data", "dataset_stats.json"))
    parser.add_argument("--min-char", type=int, default=0, help="合并时再过滤一次最小字数")
    args = parser.parse_args()

    docs, stats, dropped = collect(DEFAULT_INPUTS)
    if args.min_char:
        before = len(docs)
        docs = [doc for doc in docs if len(doc.get("text") or "") >= args.min_char]
        logger.info("按最小字数 %d 过滤：%d -> %d", args.min_char, before, len(docs))

    report = summarize(docs, stats, dropped)
    print(report)
    logger.info("\n%s", report)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
        for doc in docs:
            handle.write(json.dumps(doc, ensure_ascii=False) + "\n")

    with open(args.stats, "w", encoding="utf-8", newline="\n") as handle:
        json.dump({"total": len(docs), "chars": sum(len(d.get("text") or "") for d in docs),
                   "sources": stats, "dropped": dropped}, handle, ensure_ascii=False, indent=2)

    logger.info("写入 %s（%.2f MB）与 %s", args.out, os.path.getsize(args.out) / 1024 / 1024, args.stats)


if __name__ == "__main__":
    main()
