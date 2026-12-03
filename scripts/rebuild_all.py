"""数据补抓之后的一键重建：合并 → 切分 → 向量化 → FTS → Milvus → MySQL → 评测。

抓取脚本只负责产出 ``documents.jsonl``，这个脚本把下游全部串起来，
中途任何一步失败就停在那里（不会用半成品覆盖线上索引）。

用法::

    $env:DASHSCOPE_API_KEY='...'
    $py scripts/rebuild_all.py                 # 全流程
    $py scripts/rebuild_all.py --skip-embed    # 只重建词法部分
    $py scripts/rebuild_all.py --skip-mysql    # 不动 MySQL
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def step(title: str, argv: list[str], env: dict[str, str] | None = None) -> None:
    print(f"\n=== {title}")
    print("    " + " ".join(argv))
    started = time.time()
    process = subprocess.run(argv, cwd=str(ROOT), env=env, encoding="utf-8", errors="replace")
    elapsed = time.time() - started
    if process.returncode != 0:
        raise SystemExit(f"步骤失败（exit {process.returncode}）：{title}")
    print(f"    完成，用时 {elapsed:.1f}s")


def main() -> int:
    parser = argparse.ArgumentParser(description="补抓后的一键重建")
    parser.add_argument("--dataset", default="data/dataset.jsonl")
    parser.add_argument("--chunks", default="data/chunks.jsonl")
    parser.add_argument("--chunk-stats", default="data/chunk_stats.json")
    parser.add_argument("--max-chars", type=int, default=1000)
    parser.add_argument("--min-chars", type=int, default=300)
    parser.add_argument("--overlap", type=int, default=100)
    parser.add_argument("--embed-model", default="text-embedding-v4")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--milvus-uri", default="http://127.0.0.1:19530")
    parser.add_argument("--milvus-db", default="default")
    parser.add_argument("--collection", default="mc_chunks")
    parser.add_argument("--mysql-container", default="mc_rag_mysql")
    parser.add_argument("--mysql-seed", default="data/mysql_seed.sql")
    parser.add_argument("--skip-embed", action="store_true", help="跳过向量化（只重建词法与统计）")
    parser.add_argument("--skip-milvus", action="store_true")
    parser.add_argument("--skip-mysql", action="store_true")
    parser.add_argument("--skip-eval", action="store_true")
    args = parser.parse_args()

    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")

    step("合并各来源 JSONL", [PY, "scripts/merge_datasets.py"])

    step(
        "重新切分",
        [
            PY,
            "scripts/chunk_dataset.py",
            "--input",
            args.dataset,
            "--out",
            args.chunks,
            "--stats",
            args.chunk_stats,
            "--max-chars",
            str(args.max_chars),
            "--min-chars",
            str(args.min_chars),
            "--overlap",
            str(args.overlap),
        ],
        env,
    )

    if not args.skip_embed:
        if not env.get("DASHSCOPE_API_KEY") and not env.get("MC_RAG_EMBED_KEY"):
            raise SystemExit("向量化需要 DASHSCOPE_API_KEY（或 MC_RAG_EMBED_KEY）")
        step(
            "向量化（断点续跑，只补新增块）",
            [
                PY,
                "scripts/embed_chunks.py",
                "--model",
                args.embed_model,
                "--batch-size",
                str(args.batch_size),
                "--workers",
                str(args.workers),
            ],
            env,
        )

    step("重建 FTS 索引", [PY, "scripts/build_fts.py", "--rebuild"], env)

    if not args.skip_milvus:
        step(
            "导入 Milvus",
            [
                PY,
                "scripts/import_milvus.py",
                "--uri",
                args.milvus_uri,
                "--db",
                args.milvus_db,
                "--collection",
                args.collection,
                "--batch",
                "500",
                "--recreate",
            ],
            env,
        )

    if not args.skip_mysql:
        step("导出 MySQL 种子", [PY, "scripts/export_mysql.py", "--out", args.mysql_seed], env)
        seed = str(ROOT / args.mysql_seed)
        step(
            "拷进容器",
            ["docker", "cp", seed, f"{args.mysql_container}:/tmp/seed.sql"],
            env,
        )
        step(
            "导入 MySQL",
            [
                "docker",
                "exec",
                args.mysql_container,
                "sh",
                "-c",
                "mysql -uroot -p123456 --max-allowed-packet=64M mc_rag < /tmp/seed.sql",
            ],
            env,
        )

    if not args.skip_eval:
        step(
            "评测（milvus-hybrid）",
            [
                PY,
                "scripts/eval_retrieval.py",
                "--backend",
                "milvus-hybrid",
                "--top",
                "10",
                "--milvus-db",
                args.milvus_db,
            ],
            env,
        )

    print("\n全部完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
