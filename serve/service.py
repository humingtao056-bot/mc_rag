"""MC_RAG 服务层：把 scripts/ask.py 的问答链路包成可复用的对象。

设计要点：
- **不复制问答逻辑**：参数表直接复用 `scripts/ask.py` 的 `build_parser()`，
  答案生成直接调用 `ask.answer_question()`，命令行与服务永远走同一条链路。
- **默认值面向本机**（本地 bge-m3 8100 / 本地重排 8101 / BERT 意图 8102 / Milvus 19530），
  都可以用环境变量或构造参数覆盖，方便以后搬去小主机。
- **懒初始化 + 锁**：向量库连接和 embedding 客户端第一次问答时才建，
  服务启动不受 Milvus 是否就绪影响；`ThreadingHTTPServer` 下用锁保证只建一次。
"""

from __future__ import annotations

import importlib.util
import os
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"

DEFAULT_COLLECTION = os.environ.get("MC_RAG_COLLECTION", "mc_chunks_bgem3")
DEFAULT_EMBED_BASE_URL = os.environ.get("MC_RAG_EMBED_BASE_URL", "http://127.0.0.1:8100/v1")
DEFAULT_EMBED_MODEL = os.environ.get("MC_RAG_EMBED_MODEL", "bge-m3")
DEFAULT_MILVUS_URI = os.environ.get("MC_RAG_MILVUS_URI", "http://127.0.0.1:19530")
DEFAULT_MILVUS_DB = os.environ.get("MC_RAG_MILVUS_DB", "default")
DEFAULT_INTENT_URL = os.environ.get("MC_RAG_INTENT_URL", "http://127.0.0.1:8102")
DEFAULT_RERANK_URL = os.environ.get("MC_RAG_RERANK_URL", "http://127.0.0.1:8101/rerank")
DEFAULT_SPARSE_URL = os.environ.get("MC_RAG_SPARSE_URL", "http://127.0.0.1:8100/sparse")


def _load_ask_module():
    """按路径加载 scripts/ask.py（scripts 不是包，不能直接 import）。"""
    path = PROJECT_ROOT / "scripts" / "ask.py"
    spec = importlib.util.spec_from_file_location("mcrag_ask", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


ask = _load_ask_module()

from base.logger import logger  # noqa: E402
from embed.client import EmbeddingClient, EmbeddingError  # noqa: E402
from store.milvus import MilvusError, MilvusStore  # noqa: E402


class RagService:
    """一次进程内复用的问答服务。线程安全（初始化加锁，问答本身无共享可变状态）。"""

    def __init__(self, **overrides) -> None:
        # 空值代表"用默认"，不要覆盖掉 ask.py 里的默认值
        self.overrides = {k: v for k, v in overrides.items() if v not in (None, "", False)}
        self.overrides.setdefault("collection", DEFAULT_COLLECTION)
        self.overrides.setdefault("embed_base_url", DEFAULT_EMBED_BASE_URL)
        self.overrides.setdefault("embed_model", DEFAULT_EMBED_MODEL)
        self.overrides.setdefault("embed_key", "local")
        self.overrides.setdefault("milvus_uri", DEFAULT_MILVUS_URI)
        self.overrides.setdefault("milvus_db", DEFAULT_MILVUS_DB)
        self.overrides.setdefault("intent_url", DEFAULT_INTENT_URL)
        self.overrides.setdefault("fts_db", str(DATA_DIR / "fts.sqlite3"))
        self.overrides.setdefault("parents_db", str(DATA_DIR / "parents.sqlite3"))
        self.overrides.setdefault("strategy", os.environ.get("MC_RAG_STRATEGY", "direct"))
        self.overrides.setdefault("sparse_url", os.environ.get("MC_RAG_SPARSE_URL", DEFAULT_SPARSE_URL))
        self.overrides.setdefault("sparse_db", str(DATA_DIR / "sparse.sqlite3"))
        self.overrides.setdefault("sparse_weight", os.environ.get("MC_RAG_SPARSE_WEIGHT", "0.8"))
        # 稀疏那一路："检索指标加分、答案指标减分"（R@1 57.8%→64.1%，但 citation_hit 73.4%→68.8%），
        # 所以默认关闭，需要时设 MC_RAG_USE_SPARSE=1 打开
        self.overrides.setdefault("use_sparse",
                                  os.environ.get("MC_RAG_USE_SPARSE", "0") not in ("0", "false", "False"))
        # FQA 问答库：只在"近似重复问法"（≥0.92）时直答，实测够安全，服务里默认开着
        self.overrides.setdefault("fqa",
                                  os.environ.get("MC_RAG_FQA", "1") not in ("0", "false", "False"))
        self.overrides.setdefault("fqa_collection", os.environ.get("MC_RAG_FQA_COLLECTION", "mc_fqa"))
        self.overrides.setdefault("fqa_threshold", os.environ.get("MC_RAG_FQA_THRESHOLD", "0.92"))

        self._lock = threading.Lock()
        self._args = None
        self._embed = None
        self._store = None
        self.started_at = time.time()
        self.stats = {"questions": 0, "errors": 0, "chitchat": 0, "fqa": 0, "tokens": 0}
        self._stats_lock = threading.Lock()

    # -- 初始化 ---------------------------------------------------------
    def args(self):
        if self._args is None:
            with self._lock:
                if self._args is None:
                    argv: list[str] = []
                    for key, value in self.overrides.items():
                        if isinstance(value, bool):
                            if value:
                                argv.append("--" + key.replace("_", "-"))
                            continue
                        argv.extend(["--" + key.replace("_", "-"), str(value)])
                    if os.environ.get("MC_RAG_INTENT_GATE", "1") not in ("0", "false", "False"):
                        argv.append("--intent-gate")
                    self._args = ask.build_parser().parse_args(argv)
        return self._args

    def clients(self):
        if self._embed is None or self._store is None:
            with self._lock:
                if self._embed is None or self._store is None:
                    args = self.args()
                    embed_key = (args.embed_key or os.environ.get("MC_RAG_EMBED_KEY")
                                 or os.environ.get("DASHSCOPE_API_KEY") or "local")
                    embed = EmbeddingClient(base_url=args.embed_base_url, model=args.embed_model,
                                            api_key=embed_key)
                    store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
                    store.count(args.collection)  # 早失败：集合不存在时立刻报错
                    self._embed, self._store = embed, store
        return self._embed, self._store

    # -- 问答 -----------------------------------------------------------
    def answer(self, question: str, top: int | None = None, doc_type: str | None = None,
               dry_run: bool = False, strategy: str | None = None) -> dict:
        args = self.args()
        # 请求级覆盖：复制一份，避免并发请求互相串参数
        import copy

        local = copy.copy(args)
        if top:
            local.top = int(top)
        if doc_type is not None:
            local.doc_type = doc_type
        if strategy:
            local.strategy = strategy
        local.dry_run = bool(dry_run)

        started = time.perf_counter()
        embed, store = self.clients()
        result = ask.answer_question(question, local, embed, store)
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        payload = {
            "question": question,
            "answer": result.get("answer", ""),
            "gate": result.get("gate", "rag"),
            "fqa": result.get("fqa"),
            "intent": result.get("intent"),
            "citations": [
                {
                    "index": src["index"],
                    "title": src["title"],
                    "heading": src.get("heading_text", ""),
                    "doc_type": src.get("doc_type", ""),
                    "doc_id": src.get("doc_id", ""),
                    "url": src.get("url", ""),
                }
                for src in result.get("cited", [])
            ],
            "sources": [
                {
                    "index": src["index"],
                    "title": src["title"],
                    "heading": src.get("heading_text", ""),
                    "doc_type": src.get("doc_type", ""),
                    "url": src.get("url", ""),
                    "chars": len(src.get("text") or ""),
                }
                for src in result.get("sources", [])
            ],
            "usage": result.get("usage") or {},
            "model": result.get("model", ""),
            "elapsed_ms": elapsed_ms,
        }
        if dry_run:
            payload["context"] = result.get("context", "")
            payload["messages"] = result.get("messages", [])
        with self._stats_lock:
            self.stats["questions"] += 1
            if payload["gate"] == "chitchat":
                self.stats["chitchat"] += 1
            if payload["gate"] == "fqa":
                self.stats["fqa"] = self.stats.get("fqa", 0) + 1
            self.stats["tokens"] += int((payload["usage"] or {}).get("total_tokens") or 0)
        return payload

    # -- 健康检查 -------------------------------------------------------
    def health(self, deep: bool = False) -> dict:
        """逐项探活：都是 1 秒级超时，任何一个挂了都不影响页面打开。"""
        import json
        import urllib.request

        def probe(url: str, timeout: float = 1.5) -> tuple[bool, dict | str]:
            try:
                with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 本机地址
                    body = resp.read(4096).decode("utf-8", "replace")
                try:
                    return True, json.loads(body)
                except json.JSONDecodeError:
                    return True, body[:120]
            except Exception as exc:  # noqa: BLE001 - 探活只要能给出原因
                return False, str(exc)[:160]

        args = self.args()
        embed_ok, embed_detail = probe(args.embed_base_url.rstrip("/") + "/models")
        rerank_ok, rerank_detail = probe(DEFAULT_RERANK_URL.replace("/rerank", "/health"))
        intent_ok, intent_detail = probe(args.intent_url.rstrip("/") + "/health")

        milvus_ok, milvus_detail = False, "未探测"
        if deep:
            try:
                store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
                milvus_detail = {"rows": store.count(args.collection), "collection": args.collection}
                milvus_ok = True
            except MilvusError as exc:
                milvus_detail = str(exc)[:200]
        else:
            # 浅探活：只连 TCP 端口，不查行数（快、不受集合状态影响）
            import socket
            from urllib.parse import urlparse

            parsed = urlparse(args.milvus_uri)
            sock = socket.socket()
            sock.settimeout(0.6)
            try:
                milvus_ok = sock.connect_ex((parsed.hostname or "127.0.0.1", parsed.port or 19530)) == 0
                milvus_detail = "端口可达（未查行数）" if milvus_ok else "连接被拒绝"
            finally:
                sock.close()

        fts_path = Path(args.fts_db)
        return {
            "ok": embed_ok and milvus_ok and fts_path.exists(),
            "uptime_s": int(time.time() - self.started_at),
            "services": {
                "embed": {"ok": embed_ok, "url": args.embed_base_url, "detail": embed_detail},
                "rerank": {"ok": rerank_ok, "url": DEFAULT_RERANK_URL, "detail": rerank_detail},
                "intent": {"ok": intent_ok, "url": args.intent_url, "detail": intent_detail},
                "milvus": {"ok": milvus_ok, "url": args.milvus_uri, "detail": milvus_detail},
                "fts": {"ok": fts_path.exists(), "path": str(fts_path),
                        "mb": round(fts_path.stat().st_size / 1048576, 1) if fts_path.exists() else 0},
            },
            "config": {
                "collection": args.collection,
                "provider": args.provider,
                "model": args.model or "(provider 默认)",
                "top": args.top,
                "rerank_pool": args.rerank_pool,
                "parent_expand": bool(args.parent_expand),
                "intent_gate": bool(getattr(args, "intent_gate", False)),
            },
            "stats": dict(self.stats),
        }


__all__ = ["RagService", "ask", "EmbeddingError", "MilvusError", "logger"]
