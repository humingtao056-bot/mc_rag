"""启动 MC_RAG 问答服务（HTTP + 页面）。

    python scripts/serve_api.py                       # http://127.0.0.1:8080
    python scripts/serve_api.py --port 9000 --lan     # 局域网可访问（手机同网段能打开）
    python scripts/serve_api.py --collection mc_chunks

依赖在跑：Milvus（19530）、`data/fts.sqlite3`、以及本机的三个模型服务
（`scripts/serve_local_embed.py` / `serve_local_rerank.py` / `serve_local_intent.py`）。
用 `scripts/start_stack.py` 可以一次性把它们带起来。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from base.logger import setup_logger  # noqa: E402
from serve.app import serve  # noqa: E402
from serve.service import (  # noqa: E402
    DEFAULT_COLLECTION,
    DEFAULT_EMBED_BASE_URL,
    DEFAULT_EMBED_MODEL,
    DEFAULT_INTENT_URL,
    DEFAULT_MILVUS_DB,
    DEFAULT_MILVUS_URI,
    RagService,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="MC_RAG 问答服务（HTTP + 单页界面）")
    parser.add_argument("--host", default=os.environ.get("MC_RAG_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MC_RAG_PORT", "8080")))
    parser.add_argument("--lan", action="store_true", help="监听 0.0.0.0，同网段设备可访问")
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    parser.add_argument("--milvus-uri", default=DEFAULT_MILVUS_URI)
    parser.add_argument("--milvus-db", default=DEFAULT_MILVUS_DB)
    parser.add_argument("--embed-base-url", default=DEFAULT_EMBED_BASE_URL)
    parser.add_argument("--embed-model", default=DEFAULT_EMBED_MODEL)
    parser.add_argument("--intent-url", default=DEFAULT_INTENT_URL)
    parser.add_argument("--provider", default=os.environ.get("MC_RAG_LLM_PROVIDER", "deepseek"))
    parser.add_argument("--model", default=os.environ.get("MC_RAG_LLM_MODEL", ""))
    parser.add_argument("--top", type=int, default=6, help="送进上下文的片段数")
    parser.add_argument("--rerank-pool", type=int, default=0, help="重排前 N 篇（0 关闭，默认）")
    parser.add_argument("--doc-type", default="", help="只检索某类内容（留空=全部）")
    parser.add_argument("--strategy", choices=("direct", "hyde", "subquery", "backtrack", "auto"),
                        default=os.environ.get("MC_RAG_STRATEGY", "direct"),
                        help="查询策略；hyde/subquery/backtrack 每次会多花一次对话模型调用")
    parser.add_argument("--no-intent-gate", action="store_true", help="关闭意图门，所有问题都检索")
    parser.add_argument("--deep-health", action="store_true", help="/api/health 里额外查 Milvus 行数（慢一点）")
    args = parser.parse_args()

    setup_logger(logger_file=os.path.join(PROJECT_ROOT, "logs", "serve_api.log"))
    host = "0.0.0.0" if args.lan else args.host

    service = RagService(
        collection=args.collection,
        milvus_uri=args.milvus_uri,
        milvus_db=args.milvus_db,
        embed_base_url=args.embed_base_url,
        embed_model=args.embed_model,
        intent_url=args.intent_url,
        provider=args.provider,
        model=args.model,
        top=args.top,
        rerank_pool=args.rerank_pool,
        doc_type=args.doc_type,
        strategy=args.strategy,
    )
    if args.no_intent_gate:
        os.environ["MC_RAG_INTENT_GATE"] = "0"
        service._args = None  # 让下一次 args() 重新按环境变量构造

    serve(host, args.port, service, deep_health=args.deep_health)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
