"""
    质检：scripts/qc.py

    对抓取产物做基本检查，输出统计与可疑样本：

        python scripts/qc.py                       # 默认检查 data/output/documents.jsonl
        python scripts/qc.py --input data/output/documents.jsonl --sample 3

    检查项：
      - 条数 / 字数分布 / 标题数分布
      - doc_id 与 content_sha256 是否重复
      - 正文残留的噪声（引用角标 [1]、编辑链接、空表格行、超长行）
      - 每条记录是否缺关键字段
"""
import argparse
import json
import os
import re
import statistics
import sys
from collections import Counter

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

NOISE_PATTERNS = {
    # [1] 这类引用角标；排除 [12345]、[ABC45] 这类代码示例
    "引用角标": re.compile(r"(?<![0-9A-Za-z])\[\d{1,2}\](?![0-9A-Za-z])"),
    "编辑链接": re.compile(r"\[\s*编辑"),
    "编辑源代码": re.compile(r"编辑源代码"),
    # 只有分隔符的表格行，如 " | | "；空行不算
    "空表格行": re.compile(r"^[ \t]*\|[ \t|]*$", re.M),
    "模板残留": re.compile(r"\{\{|\}\}"),
    # 注意：命令语法 <target>、<player: target> 是正文本身，会被误报
    "HTML 残留": re.compile(r"<[a-zA-Z/][^>]{0,40}>"),
    "连续分隔符": re.compile(r"\|\s*\|\s*\|"),
}
REQUIRED_FIELDS = ("doc_id", "site", "lang", "title", "url", "text", "char_count")


def load(path):
    records = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def main(argv=None):
    parser = argparse.ArgumentParser(description="MC_RAG 数据质检")
    parser.add_argument("--input", default=os.path.join(PROJECT_ROOT, "data", "output", "documents.jsonl"))
    parser.add_argument("--sample", type=int, default=0, help="打印多少条样本正文开头")
    parser.add_argument("--sample-chars", type=int, default=400, help="样本正文打印多少字")
    args = parser.parse_args(argv)

    if not os.path.exists(args.input):
        print(f"找不到文件：{args.input}")
        return 1

    records = load(args.input)
    if not records:
        print("文件为空")
        return 1

    chars = [r.get("char_count", 0) for r in records]
    headings = [len(r.get("headings") or []) for r in records]
    doc_ids = Counter(r.get("doc_id") for r in records)
    hashes = Counter(r.get("content_sha256") for r in records)

    print(f"文件：{args.input}")
    print(f"条数：{len(records)}")
    print(f"总字数：{sum(chars)}  平均：{statistics.mean(chars):.0f}  "
          f"中位：{statistics.median(chars):.0f}  最小：{min(chars)}  最大：{max(chars)}")
    print(f"标题数：平均 {statistics.mean(headings):.1f}，最多 {max(headings)}，"
          f"无小节条目 {sum(1 for h in headings if h == 0)} 条")

    dup_ids = [k for k, v in doc_ids.items() if v > 1]
    dup_hashes = [k for k, v in hashes.items() if v > 1 and k]
    print(f"重复 doc_id：{len(dup_ids)}  重复正文哈希：{len(dup_hashes)}")
    for k in dup_ids[:5]:
        print(f"  - 重复 doc_id：{k}")
    for k in dup_hashes[:5]:
        print(f"  - 重复哈希：{k}")

    missing = 0
    for r in records:
        lack = [f for f in REQUIRED_FIELDS if not r.get(f)]
        if lack:
            missing += 1
            print(f"  - 缺字段 {lack}：{r.get('title')}")
    print(f"缺关键字段：{missing} 条")

    print("\n噪声检查（命中条目数 / 命中次数合计）：")
    for name, pattern in NOISE_PATTERNS.items():
        hits = sum(1 for r in records if pattern.search(r.get("text", "")))
        total = sum(len(pattern.findall(r.get("text", ""))) for r in records)
        print(f"  {name}: {hits} 条 / {total} 次")

    long_lines = 0
    for r in records:
        for line in r.get("text", "").split("\n"):
            if len(line) > 800:
                long_lines += 1
    print(f"  超长行(>800 字)：{long_lines} 行")

    cats = Counter(c for r in records for c in (r.get("categories") or []))
    print(f"\n分类覆盖：{len(cats)} 个，Top 10：{cats.most_common(10)}")

    for index, record in enumerate(records[: args.sample], start=1):
        print(f"\n--- 样本 {index}：{record.get('title')} "
              f"({record.get('char_count')} 字, {len(record.get('headings') or [])} 标题) ---")
        print(record.get("text", "")[: args.sample_chars])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
