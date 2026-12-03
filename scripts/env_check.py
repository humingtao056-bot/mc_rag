"""一条命令看清环境和依赖服务是否就绪。

    $py = 'D:\\download\\anaconda-2025\\envs\\Machinelearn_py_3_12\\python.exe'
    & $py -X utf8 scripts\\env_check.py
    & $py -X utf8 scripts\\env_check.py --json

检查项：解释器版本、torch/CUDA、五个模型/接口服务、Milvus 行数、本地数据文件。
全部就绪退出码 0，否则 1（方便写进启动脚本）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

SERVICES = [
    ("embed 8100", "http://127.0.0.1:8100/v1/models"),
    ("rerank 8101", "http://127.0.0.1:8101/health"),
    ("intent 8102", "http://127.0.0.1:8102/health"),
    ("sparse 8103", "http://127.0.0.1:8103/health"),
    ("api 8080", "http://127.0.0.1:8080/api/health"),
    ("agent 8090", "http://127.0.0.1:8090/api/health"),
]

DATA_FILES = [
    ("data/dataset.jsonl", "语料"),
    ("data/chunks.jsonl", "切片"),
    ("data/fts.sqlite3", "FTS 索引"),
    ("data/vectors_bgem3/vectors.f32", "向量"),
    ("data/sparse.sqlite3", "稀疏倒排"),
]


def probe(url: str, timeout: float = 2.0) -> tuple[bool, str]:
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 本机地址
            body = resp.read(120).decode("utf-8", "replace").strip()
            ms = (time.perf_counter() - started) * 1000
            return True, f"{resp.status} {ms:.0f}ms {body[:60]}"
    except Exception as exc:  # noqa: BLE001 - 检查用，任何异常都算不通
        return False, type(exc).__name__


def check_torch() -> dict:
    try:
        import torch  # noqa: PLC0415 - 只在需要时导入，避免无 torch 环境直接崩
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"torch 不可用：{type(exc).__name__}"}
    cuda = bool(torch.cuda.is_available())
    detail = f"torch {torch.__version__} cuda={cuda}"
    if cuda:
        detail += f" device={torch.cuda.get_device_name(0)}"
    return {"ok": True, "detail": detail}


def check_milvus() -> dict:
    try:
        from store.milvus import MilvusStore  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"导入失败：{type(exc).__name__}"}
    try:
        store = MilvusStore(uri="http://127.0.0.1:19530", db_name="default")
        rows = store.count("mc_chunks_bgem3")
        return {"ok": True, "detail": f"mc_chunks_bgem3 {rows} 行"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:120]}


def check_db() -> dict:
    try:
        from store import db as dbmod  # noqa: PLC0415
        from store.forum import ForumStore  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"导入失败：{type(exc).__name__}"}
    if not dbmod.available(force=True):
        return {"ok": False, "detail": f"MySQL 连不上（{dbmod.dsn()}），回退 SQLite"}
    try:
        forum = ForumStore()
        posts = forum.list_posts(status=("published", "pending_admin"), limit=100)
        with dbmod.connect() as conn:
            users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        return {"ok": True, "detail": f"MySQL {dbmod.dsn()} users={users} posts={len(posts)}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:120]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    report: dict = {
        "python": {"ok": sys.version_info[:2] == (3, 12), "detail": sys.version.split()[0] + f" ({sys.executable})"},
        "torch": check_torch(),
        "services": [],
        "milvus": check_milvus(),
        "mysql": check_db(),
        "data": [],
    }
    for name, url in SERVICES:
        ok, detail = probe(url)
        report["services"].append({"name": name, "ok": ok, "detail": detail})
    for rel, label in DATA_FILES:
        path = PROJECT_ROOT / rel
        exists = path.exists()
        size = path.stat().st_size if exists else 0
        report["data"].append({"name": label, "path": rel, "ok": exists, "detail": f"{size / 1048576:.1f} MB" if exists else "缺失"})

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"python   {'OK ' if report['python']['ok'] else 'BAD'} {report['python']['detail']}")
        print(f"torch    {'OK ' if report['torch']['ok'] else 'BAD'} {report['torch']['detail']}")
        print(f"milvus   {'OK ' if report['milvus']['ok'] else 'BAD'} {report['milvus']['detail']}")
        print(f"mysql    {'OK ' if report['mysql']['ok'] else 'BAD'} {report['mysql']['detail']}")
        for item in report["services"]:
            print(f"{item['name']:<11}{'OK ' if item['ok'] else '-- '} {item['detail']}")
        for item in report["data"]:
            print(f"{item['name']:<10}{'OK ' if item['ok'] else '-- '} {item['detail']}")

    ok = all(v["ok"] for k, v in report.items() if isinstance(v, dict)) and all(
        x["ok"] for x in report["services"] + report["data"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
