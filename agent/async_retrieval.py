"""检索的异步版：embedding（8100）与 Milvus（19530）都走 httpx.AsyncClient。

为什么单独写一份而不是把 ``retrieve/pipeline.py`` 改成 async：

- 那条链路是同步库拼起来的（embedding 用 urllib、Milvus 用 urllib、FTS 用 sqlite3），
  改造要动 `scripts/ask.py`、`scripts/eval_retrieval.py`、`serve/`、`agent/` 四处调用方，
  风险大而且评测脚本得整体跟着改。
- 这里只把**两个真正的网络 I/O** 换成异步，融合、去重、重排全部复用同步实现
  （它们是纯 Python，几毫秒，占线程也无所谓），这样两条路径的结果天然一致——
  `scripts/test_async_retrieval.py` 就是拿 64 条评测问题逐条比 doc_id 列表。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import anyio
import httpx

from agent import config as agent_config
from retrieve import fts as fts_module
from retrieve import hybrid, pipeline

#: FQA 集合的返回字段（与 retrieve/fqa.py 的 OUTPUT_FIELDS 保持一致）
FQA_FIELDS = ["fqa_id", "question", "answer", "doc_id", "chunk_id", "doc_type", "title", "url"]


@dataclass
class AsyncRetrievalOptions:
    collection: str = agent_config.COLLECTION
    fts_db: str = agent_config.FTS_DB
    candidates: int = agent_config.CANDIDATES
    top: int = agent_config.TOP_K
    doc_type: str = ""
    max_per_doc: int = 2
    embed_url: str = agent_config.EMBED_BASE_URL
    embed_model: str = agent_config.EMBED_MODEL
    milvus_uri: str = agent_config.MILVUS_URI
    milvus_db: str = agent_config.MILVUS_DB
    timeout: float = 30.0

    def to_sync(self) -> pipeline.RetrieveOptions:
        return pipeline.RetrieveOptions(
            collection=self.collection,
            fts_db=self.fts_db,
            candidates=self.candidates,
            top=self.top,
            doc_type=self.doc_type,
            max_per_doc=self.max_per_doc,
        )


class _StaticStore:
    """把已经拿到的 Milvus 原始命中伪装成 store，好复用 ``pipeline.milvus_hits`` 的归一化。"""

    def __init__(self, raw: list) -> None:
        self._raw = raw

    def search(self, name, vector, limit=5, expr="", output_fields=None, metric="IP"):  # noqa: ANN001
        return self._raw


_CLIENT: httpx.AsyncClient | None = None


def shared_client(options: AsyncRetrievalOptions | None = None) -> httpx.AsyncClient:
    """进程内复用一个连接池。

    httpx 的 AsyncClient 绑定事件循环，所以这里只在"同一个 loop"里复用；
    服务端（uvicorn）只有一个 loop，天然安全；测试里每次 ``asyncio.run`` 会换 loop，
    那时把 ``_CLIENT`` 置空再取即可。
    """
    global _CLIENT
    if _CLIENT is None or _CLIENT.is_closed:
        opts = options or AsyncRetrievalOptions()
        _CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(opts.timeout, connect=5.0),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )
    return _CLIENT


async def aclose() -> None:
    global _CLIENT
    if _CLIENT is not None and not _CLIENT.is_closed:
        await _CLIENT.aclose()
    _CLIENT = None


async def embed_one(client: httpx.AsyncClient, text: str, options: AsyncRetrievalOptions) -> list[float]:
    url = options.embed_url.rstrip("/") + "/embeddings"
    payload = {"model": options.embed_model, "input": [text], "encoding_format": "float"}
    resp = await client.post(url, json=payload)
    resp.raise_for_status()
    data = resp.json()
    rows = data.get("data") or []
    if not rows:
        raise RuntimeError(f"embedding 返回为空：{data}")
    return list(rows[0]["embedding"])


async def milvus_search(client: httpx.AsyncClient, vector: list[float],
                        options: AsyncRetrievalOptions, collection: str = "",
                        output_fields: list[str] | None = None,
                        candidates: int = 0, doc_type: str = "") -> list:
    url = options.milvus_uri.rstrip("/") + "/v2/vectordb/entities/search"
    payload = {
        "collectionName": collection or options.collection,
        "data": [vector],
        "annsField": "dense_vector",
        "limit": candidates or options.candidates,
        "outputFields": output_fields or ["chunk_id", "doc_id", "doc_type", "title",
                                          "heading_text", "url", "char_count"],
        "searchParams": {"metricType": "IP", "params": {}},
    }
    if (doc_type or options.doc_type) and not collection:
        payload["filter"] = f'doc_type == "{doc_type or options.doc_type}"'
    if options.milvus_db and options.milvus_db != "default":
        payload["dbName"] = options.milvus_db
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    resp = await client.post(url, json=payload, headers=headers)
    resp.raise_for_status()
    data = resp.json()
    hits = data if isinstance(data, list) else (data.get("data") or [])
    if hits and isinstance(hits[0], list):
        hits = hits[0]
    return hits or []


async def fqa_lookup(question: str, options: AsyncRetrievalOptions | None = None,
                     collection: str = "", threshold: float | None = None) -> dict | None:
    """FQA 直答的异步版：一次 embedding + 一次 Milvus 查询，命中返回 dict，否则 None。

    返回的 dict 字段与 ``retrieve.fqa.FqaHit`` 一致（question/answer/score/fqa_id/...），
    QA 图拿到后会直接拼成 FqaHit 用，所以这里不要自作主张改名。
    """
    opts = options or AsyncRetrievalOptions()
    name = collection or agent_config.FQA_COLLECTION
    limit = agent_config.FQA_THRESHOLD if threshold is None else threshold

    client = shared_client(opts)
    vector = await embed_one(client, question, opts)
    raw = await milvus_search(client, vector, opts, collection=name,
                              output_fields=FQA_FIELDS, candidates=1)
    if not raw:
        return None
    hit = raw[0] if isinstance(raw[0], dict) else {}
    if not hit:
        return None
    score = float(hit.get("distance") or hit.get("score") or 0.0)
    if score < float(limit):
        return None
    return {
        "question": hit.get("question") or "",
        "answer": hit.get("answer") or "",
        "score": round(score, 4),
        "fqa_id": str(hit.get("fqa_id") or ""),
        "doc_id": str(hit.get("doc_id") or ""),
        "chunk_id": str(hit.get("chunk_id") or ""),
        "doc_type": hit.get("doc_type") or "",
        "title": hit.get("title") or "",
        "url": hit.get("url") or "",
    }


async def retrieve(question: str, options: AsyncRetrievalOptions | None = None,
                   reranker=None) -> list[dict]:
    """等价于 ``pipeline.hybrid_retrieve``，但稠密那一路完全异步。"""
    opts = options or AsyncRetrievalOptions()
    sync_opts = opts.to_sync()

    client = shared_client(opts)
    vector = await embed_one(client, question, opts)
    raw = await milvus_search(client, vector, opts)

    vec_hits = pipeline.milvus_hits(_StaticStore(raw), opts.collection, vector, opts.candidates,
                                    f'doc_type == "{opts.doc_type}"' if opts.doc_type else "")
    # FTS 是本地 sqlite（毫秒级），放线程里跑一下就行，不值得再写一版异步
    lex_hits = await anyio.to_thread.run_sync(
        lambda: fts_module.search(question, limit=opts.candidates,
                                  doc_type=opts.doc_type or None, db_path=opts.fts_db))

    fused_top = sync_opts.top * 4
    fused = hybrid.fuse([vec_hits, lex_hits], weights=[1.0, 1.0], top=fused_top,
                        dedupe=None, query=question)
    return pipeline.select_and_trim(fused, sync_opts)


def retrieve_sync(question: str, options: AsyncRetrievalOptions | None = None) -> list[dict]:
    """同参数的同步版（给对比测试与回退用）。"""
    opts = options or AsyncRetrievalOptions()
    from embed.client import EmbeddingClient
    from store.milvus import MilvusStore

    embed_client = EmbeddingClient(opts.embed_url, model=opts.embed_model)
    store = MilvusStore(opts.milvus_uri, db_name=opts.milvus_db)
    return pipeline.hybrid_retrieve(question, embed_client, store, opts.to_sync())


def _dump(hits: list[dict]) -> str:
    return json.dumps([h.get("doc_id") for h in hits], ensure_ascii=False)
