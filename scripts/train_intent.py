"""用中文 BERT（bert-base-chinese）微调意图分类器：专业问题 vs 非专业。

参考模板 ``Rag_qa`` 的做法：用户问题先进意图识别，非专业（闲聊、别的技术栈、别的游戏）
直接交给大模型，专业问题才进 RAG 检索。这里用我们自己的数据（``data/intent_train.jsonl``，
由 ``scripts/gen_intent_data.py`` 生成）微调一个二分类器。

**要用带 torch 的解释器跑**——就是全栈统一的那个 conda 环境（$py），它同时装了 torch 和 CUDA 支持::

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py scripts\\train_intent.py --train data\\intent_train.jsonl --out models\\intent_clf_mc

产物：``models/intent_clf_mc/``（config.json / model.safetensors / tokenizer 文件）
指标：``logs/intent_metrics.json``、控制台打印 confusion matrix。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_BASE = os.path.join(PROJECT_ROOT, "models", "bert-base-chinese")


def load_rows(path: str) -> list[dict]:
    rows: list[dict] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            text = (obj.get("text") or "").strip()
            label = obj.get("label")
            if not text or label not in (0, 1):
                continue
            rows.append({"text": text, "label": int(label)})
    return rows


def split_rows(rows: list[dict], val_ratio: float, seed: int) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    pos = [r for r in rows if r["label"] == 1]
    neg = [r for r in rows if r["label"] == 0]
    rng.shuffle(pos)
    rng.shuffle(neg)
    n_pos_val = max(1, int(len(pos) * val_ratio))
    n_neg_val = max(1, int(len(neg) * val_ratio))
    val = pos[:n_pos_val] + neg[:n_neg_val]
    train = pos[n_pos_val:] + neg[n_neg_val:]
    rng.shuffle(train)
    rng.shuffle(val)
    return train, val


def metrics(y_true: list[int], y_pred: list[int]) -> dict:
    tp = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 1)
    tn = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 0)
    fp = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 1)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 0)
    total = max(1, len(y_true))

    def _f1(tp_: int, fp_: int, fn_: int) -> float:
        p = tp_ / (tp_ + fp_) if tp_ + fp_ else 0.0
        r = tp_ / (tp_ + fn_) if tp_ + fn_ else 0.0
        return 2 * p * r / (p + r) if p + r else 0.0

    return {
        "accuracy": round((tp + tn) / total, 4),
        "precision_pos": round(tp / (tp + fp), 4) if tp + fp else 0.0,
        "recall_pos": round(tp / (tp + fn), 4) if tp + fn else 0.0,
        "f1_pos": round(_f1(tp, fp, fn), 4),
        "f1_neg": round(_f1(tn, fn, fp), 4),
        "macro_f1": round((_f1(tp, fp, fn) + _f1(tn, fn, fp)) / 2, 4),
        "confusion": {"tp": tp, "tn": tn, "fp": fp, "fn": fn},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="微调意图分类器")
    parser.add_argument("--train", default=os.path.join("data", "intent_train.jsonl"))
    parser.add_argument("--base-model", default=DEFAULT_BASE)
    parser.add_argument("--out", default=os.path.join("models", "intent_clf_mc"))
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--max-len", type=int, default=64)
    parser.add_argument("--val-ratio", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=20261111)
    parser.add_argument("--max-samples", type=int, default=0)
    args = parser.parse_args(argv)

    import torch
    from torch.utils.data import DataLoader, Dataset
    from transformers import (BertForSequenceClassification, BertTokenizerFast,
                              get_linear_schedule_with_warmup)

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    rows = load_rows(args.train)
    if args.max_samples:
        rows = rows[:args.max_samples]
    train_rows, val_rows = split_rows(rows, args.val_ratio, args.seed)
    print(f"样本 {len(rows)} 条（专业 {sum(1 for r in rows if r['label'] == 1)} / "
          f"非专业 {sum(1 for r in rows if r['label'] == 0)}）；"
          f"训练 {len(train_rows)} / 验证 {len(val_rows)}；设备 {device}")

    tokenizer = BertTokenizerFast.from_pretrained(args.base_model)

    class IntentDataset(Dataset):
        def __init__(self, items: list[dict]):
            self.items = items

        def __len__(self) -> int:
            return len(self.items)

        def __getitem__(self, index: int) -> dict:
            item = self.items[index]
            enc = tokenizer(item["text"], truncation=True, max_length=args.max_len,
                            padding="max_length", return_tensors="pt")
            return {
                "input_ids": enc["input_ids"][0],
                "attention_mask": enc["attention_mask"][0],
                "token_type_ids": enc["token_type_ids"][0],
                "labels": torch.tensor(item["label"], dtype=torch.long),
            }

    train_loader = DataLoader(IntentDataset(train_rows), batch_size=args.batch_size, shuffle=True)
    val_loader = DataLoader(IntentDataset(val_rows), batch_size=args.batch_size)

    model = BertForSequenceClassification.from_pretrained(args.base_model, num_labels=2)
    model.to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    total_steps = max(1, len(train_loader) * args.epochs)
    scheduler = get_linear_schedule_with_warmup(optimizer, int(total_steps * 0.1), total_steps)

    def evaluate() -> tuple[dict, list[int], list[int]]:
        model.eval()
        y_true: list[int] = []
        y_pred: list[int] = []
        total_loss = 0.0
        with torch.no_grad():
            for batch in val_loader:
                batch = {k: v.to(device) for k, v in batch.items()}
                out = model(**batch)
                total_loss += float(out.loss)
                preds = out.logits.argmax(dim=-1).cpu().tolist()
                y_pred.extend(preds)
                y_true.extend(batch["labels"].cpu().tolist())
        result = metrics(y_true, y_pred)
        result["loss"] = round(total_loss / max(1, len(val_loader)), 4)
        return result, y_true, y_pred

    best = {"macro_f1": -1.0}
    history: list[dict] = []
    for epoch in range(1, args.epochs + 1):
        model.train()
        started = time.time()
        running = 0.0
        for step, batch in enumerate(train_loader, 1):
            batch = {k: v.to(device) for k, v in batch.items()}
            out = model(**batch)
            loss = out.loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad()
            running += float(loss)
            if step % 20 == 0:
                print(f"  epoch {epoch} step {step}/{len(train_loader)} loss={running / step:.4f}")
        result, _, _ = evaluate()
        result["epoch"] = epoch
        result["train_loss"] = round(running / max(1, len(train_loader)), 4)
        result["seconds"] = round(time.time() - started, 1)
        history.append(result)
        print(f"epoch {epoch}: train_loss={result['train_loss']} val_loss={result['loss']} "
              f"acc={result['accuracy']} macro_f1={result['macro_f1']} ({result['seconds']}s)")
        if result["macro_f1"] > best["macro_f1"]:
            best = result
            os.makedirs(args.out, exist_ok=True)
            model.save_pretrained(args.out)
            tokenizer.save_pretrained(args.out)
            print(f"  → 保存到 {args.out}")

    # 用最优 epoch 的权重重新评估，报最终 confusion
    model = BertForSequenceClassification.from_pretrained(args.out).to(device)
    final, y_true, y_pred = evaluate()
    report = {
        "train_file": args.train,
        "samples": len(rows),
        "train": len(train_rows),
        "val": len(val_rows),
        "epochs": args.epochs,
        "batch_size": args.batch_size,
        "lr": args.lr,
        "device": str(device),
        "history": history,
        "best": best,
        "final": final,
        "errors": [
            {"text": val_rows[i]["text"], "label": t, "pred": p}
            for i, (t, p) in enumerate(zip(y_true, y_pred)) if t != p
        ][:40],
    }
    os.makedirs("logs", exist_ok=True)
    with open(os.path.join("logs", "intent_metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"\n最终：acc={final['accuracy']} macro_f1={final['macro_f1']} "
          f"f1_pos={final['f1_pos']} f1_neg={final['f1_neg']}")
    print(f"confusion: {final['confusion']}")
    print(f"指标写入 logs/intent_metrics.json；模型在 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
