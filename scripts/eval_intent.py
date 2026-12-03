"""意图分类服务的端到端检查：专业问题（期望 1）+ 闲聊/别的领域（期望 0）。

跑之前先起服务::

    & 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe' scripts\\serve_local_intent.py
    $py scripts\\eval_intent.py

用真实业务问题（``data/eval_queries.jsonl`` 里的 64 条）+ 手写的 24 条非专业问题，
比只看验证集准确率更能说明"会不会把 Minecraft 问题误判成闲聊"。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from llm.intent import IntentClient, IntentError, has_mc_term  # noqa: E402

NEGATIVES = [
    # 打招呼 / 闲聊
    "你好呀", "在吗", "今天天气不错", "你叫什么名字", "讲个笑话", "我有点无聊",
    "晚安", "谢谢你的帮助", "你能做什么", "帮我写一首诗",
    # 别的技术栈
    "Java 的线程池怎么配置", "Python 怎么读文件", "MySQL 索引怎么优化",
    "Docker 容器启动失败怎么办", "React 的状态管理怎么做", "Linux 怎么看磁盘占用",
    # 别的游戏 / 生活
    "原神怎么快速升级", "LOL 怎么补刀才稳", "塞尔达的盾反怎么练",
    "减肥期间能不能吃米饭", "明天会下雨吗", "红烧肉怎么做",
    "帮我改一段英文简历", "股票该怎么买",
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="意图分类服务检查")
    parser.add_argument("--url", default=os.environ.get("MC_RAG_INTENT_URL", "http://127.0.0.1:8102"))
    parser.add_argument("--queries", default=os.path.join("data", "eval_queries.jsonl"))
    parser.add_argument("--threshold", type=float, default=0.6, help="判为非专业所需的最低置信度")
    parser.add_argument("--out", default=os.path.join("logs", "intent_eval.json"))
    args = parser.parse_args(argv)

    client = IntentClient(args.url)
    if not client.available():
        print(f"意图服务不可用：{args.url}（先跑 scripts/serve_local_intent.py）")
        return 2

    positives: list[str] = []
    if os.path.exists(args.queries):
        with open(args.queries, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                query = (item.get("query") or "").strip()
                if query:
                    positives.append(query)

    cases: list[tuple[str, int, str]] = [(q, 1, "professional") for q in positives]
    cases += [(q, 0, "chitchat") for q in NEGATIVES]

    rows: list[dict] = []
    tp = tn = fp = fn = 0
    for text, expected, tag in cases:
        try:
            result = client.classify(text)
        except IntentError as exc:
            print(f"调用失败：{exc}")
            return 3
        predicted = int(result["label"])
        score = float(result["score"])
        # 生产逻辑：只有置信度够高、且不含领域词，才拦下；其余一律当专业问题进 RAG
        override = has_mc_term(text)
        gated = 0 if (predicted == 0 and score >= args.threshold and not override) else 1
        rows.append({"text": text, "expected": expected, "predicted": predicted,
                     "override": override, "gated_label": gated, "score": score,
                     "ok": gated == expected})
        if expected == 1 and gated == 1:
            tp += 1
        elif expected == 0 and gated == 0:
            tn += 1
        elif expected == 0 and gated == 1:
            fp += 1
        else:
            fn += 1

    total = len(rows)
    correct = tp + tn
    misses = [r for r in rows if not r["ok"]]
    print(f"样本 {total}（专业 {len(positives)} / 非专业 {len(NEGATIVES)}），阈值 {args.threshold}")
    print(f"放行正确(tp)={tp}  拦截正确(tn)={tn}  漏拦(fp)={fp}  误拦(fn)={fn}")
    print(f"整体准确率 {correct}/{total} = {correct / total:.1%}")
    if positives:
        print(f"专业问题未被误拦：{tp}/{len(positives)} = {tp / len(positives):.1%}")
    if NEGATIVES:
        print(f"非专业问题被拦下：{tn}/{len(NEGATIVES)} = {tn / len(NEGATIVES):.1%}")
    if misses:
        print("\n未通过的样本：")
        for row in misses:
            print(f"  期望{row['expected']} 实得{row['gated_label']} "
                  f"(模型 {row['predicted']} / {row['score']:.3f})  {row['text']}")

    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump({"total": total, "tp": tp, "tn": tn, "fp": fp, "fn": fn,
                       "accuracy": round(correct / total, 4), "threshold": args.threshold,
                       "rows": rows}, fh, ensure_ascii=False, indent=2)
        print(f"\n明细写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
