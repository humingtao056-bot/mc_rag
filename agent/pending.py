"""低置信问题的待办池：知识库答不好，就记下来等补语料。

为什么要这个：知识库有 20303 篇，但玩家问法千奇百怪。把"没答好"的问题攒起来，
是唯一能持续知道"下次该补什么"的办法（参考项目的 enqueue_pending 就是这个思路）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from agent import config


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def enqueue(question: str, reason: str = "", confidence: float = 0.0, best_doc_id: str = "", session_id: str = "") -> dict:
    record = {
        "question": question.strip(),
        "reason": reason,
        "confidence": round(float(confidence), 4),
        "best_doc_id": best_doc_id,
        "session_id": session_id,
        "created_at": _now(),
    }
    path = config.PENDING_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load(limit: int = 200) -> list[dict]:
    path = config.PENDING_PATH
    if not os.path.exists(path):
        return []
    rows: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows[-limit:]


def stats() -> dict:
    rows = load(limit=100000)
    counter: dict[str, int] = {}
    for row in rows:
        counter[row.get("reason") or "unknown"] = counter.get(row.get("reason") or "unknown", 0) + 1
    return {"total": len(rows), "by_reason": counter}
