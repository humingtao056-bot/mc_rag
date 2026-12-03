"""Agent 的工具层：把"能用外部世界查的东西"收成几个函数。

设计取舍：

- 工具是**纯同步函数**，输入输出都是 JSON 可序列化的 dict；这样既能给 LLM 当
  function calling 的 schema 用，也能在测试里直接调。
- 检索工具直接复用一期 `retrieve/pipeline.py`（混合检索 + 标题/小节加分），
  不在 Agent 层重新写一遍召回逻辑——一期已经有 R@10 93.8% 的评测基线。
- 联网抓 wiki 走一期 `acquire/`（带 robots 校验、限速、gzip），避免 Agent
  自己乱抓被站点封。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from agent import config

logger = logging.getLogger("MC_RAG")

USER_AGENT = "MC-RAG-Agent/0.1 (local research assistant)"

_embed_client = None
_milvus_store = None
_wiki_client = None


# ---------------------------------------------------------------- 懒加载单例
def embed_client():
    global _embed_client
    if _embed_client is None:
        from embed.client import EmbeddingClient

        _embed_client = EmbeddingClient(
            base_url=config.EMBED_BASE_URL,
            api_key=config.EMBED_KEY,
            model=config.EMBED_MODEL,
            timeout=60,
            retries=2,
        )
    return _embed_client


def milvus_store():
    global _milvus_store
    if _milvus_store is None:
        from store.milvus import MilvusStore

        _milvus_store = MilvusStore(uri=config.MILVUS_URI, db_name=config.MILVUS_DB, timeout=60, retries=2)
    return _milvus_store


def wiki_client():
    global _wiki_client
    if _wiki_client is None:
        from acquire.http import HttpClient
        from acquire.wiki import MinecraftWiki

        http = HttpClient(
            base_url=config.MCWIKI_BASE_URL,
            user_agent=USER_AGENT,
            delay=0.6,
            timeout=config.HTTP_TIMEOUT,
            retries=2,
            respect_robots=True,
        )
        _wiki_client = MinecraftWiki(http, base_url=config.MCWIKI_BASE_URL)
    return _wiki_client


# ---------------------------------------------------------------- 工具 1：知识库
def search_kb(query: str, top_k: int = 0, doc_type: str = "") -> dict:
    """混合检索本地知识库（Milvus 稠密 + FTS5 词法 + RRF 融合）。"""
    from retrieve.pipeline import RetrieveOptions, attach_texts, hybrid_retrieve

    options = RetrieveOptions(
        collection=config.COLLECTION,
        fts_db=config.FTS_DB,
        candidates=config.CANDIDATES,
        top=top_k or config.TOP_K,
        doc_type=doc_type,
        max_per_doc=config.MAX_PER_DOC,
        rerank_pool=0,
    )
    started = time.perf_counter()
    hits = hybrid_retrieve(query, embed_client(), milvus_store(), options)
    attach_texts(hits, config.FTS_DB)  # 就地写 text，不返回新列表
    used = round((time.perf_counter() - started) * 1000, 1)
    items = []
    for hit in hits:
        text = (hit.get("text") or "").strip()
        items.append(
            {
                "doc_id": hit.get("doc_id", ""),
                "chunk_id": hit.get("chunk_id", ""),
                "title": hit.get("title", ""),
                "heading": hit.get("heading_text", ""),
                "doc_type": hit.get("doc_type", ""),
                "url": hit.get("url", ""),
                "score": round(float(hit.get("dense_score") or hit.get("score") or 0.0), 4),
                "chars": len(text),
                "text": text[: config.MAX_CHUNK_CHARS],
            }
        )
    return {"ok": True, "query": query, "count": len(items), "ms": used, "hits": items}


# ---------------------------------------------------------------- 工具 2：抓 wiki
def fetch_wiki_page(title: str, max_chars: int = 4000) -> dict:
    """按标题抓 Minecraft 中文 Wiki 正文并清洗成纯文本（robots 允许的 /w/ 页面）。"""
    from acquire.html_cleaner import clean_article

    title = (title or "").strip()
    if not title:
        return {"ok": False, "error": "标题为空"}
    try:
        page = wiki_client().fetch(title)
    except Exception as exc:  # FetchError / 超时 / 解析失败
        return {"ok": False, "title": title, "error": f"{type(exc).__name__}: {exc}"}
    cleaned = clean_article(page.html, title=page.title)
    text = cleaned.get("text") or ""
    return {
        "ok": True,
        "title": page.title,
        "url": page.url,
        "revision_id": page.revision_id,
        "categories": (page.categories or [])[:8],
        "headings": (cleaned.get("headings") or [])[:20],
        "chars": len(text),
        "truncated": len(text) > max_chars,
        "text": text[:max_chars],
    }


# ---------------------------------------------------------------- 工具 3/4：Modrinth
def _get_json(url: str, timeout: int = 15) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _modrinth(path: str, params: dict | None = None) -> object:
    url = f"{config.MODRINTH_API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return _get_json(url)


def list_game_versions(release_only: bool = True, limit: int = 12) -> dict:
    """列出 Minecraft 版本（默认只要正式版，最新的在前）。"""
    try:
        rows = _modrinth("/tag/game_version")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"ok": False, "error": f"Modrinth 不可达：{exc}"}
    items = [r for r in rows if isinstance(r, dict)]
    if release_only:
        items = [r for r in items if r.get("version_type") == "release"]
    items.sort(key=lambda r: r.get("date") or "", reverse=True)
    return {
        "ok": True,
        "count": len(items),
        "versions": [{"version": r.get("version"), "date": (r.get("date") or "")[:10]} for r in items[:limit]],
    }


def check_mod_compat(project: str, game_version: str = "", loader: str = "", limit: int = 6) -> dict:
    """查某个模组/光影（slug 或 id）在指定游戏版本/加载器下有没有可用版本。"""
    project = (project or "").strip().strip("/")
    if not project:
        return {"ok": False, "error": "project 为空"}
    try:
        proj = _modrinth(f"/project/{urllib.parse.quote(project)}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"ok": False, "error": f"Modrinth 上找不到 {project}"}
        return {"ok": False, "error": f"HTTP {exc.code}"}
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"ok": False, "error": f"Modrinth 不可达：{exc}"}

    versions = proj.get("game_versions") or []
    loaders = proj.get("loaders") or []
    matched_versions = [v for v in versions if not game_version or v == game_version]
    matched_loaders = [l for l in loaders if not loader or l.lower() == loader.lower()]

    detail = ""
    if game_version and game_version not in versions:
        latest = ", ".join(versions[-3:]) if versions else "无"
        detail = f"该模组不支持 {game_version}（它支持的最新版本里包含：{latest}）"
    elif loader and loader.lower() not in {l.lower() for l in loaders}:
        detail = f"该模组不支持 {loader} 加载器（它支持：{', '.join(loaders[:6]) or '未知'}）"

    return {
        "ok": True,
        "project": {
            "slug": proj.get("slug"),
            "title": proj.get("title"),
            "type": proj.get("project_type"),
            "downloads": proj.get("downloads"),
            "updated": (proj.get("updated") or "")[:10],
        },
        "supports": {
            "game_versions": versions[-limit:],
            "loaders": loaders,
            "compatible": bool(matched_versions and matched_loaders),
        },
        "detail": detail,
    }


# ---------------------------------------------------------------- 注册表
TOOLS: dict[str, dict] = {
    "search_kb": {
        "fn": search_kb,
        "description": "检索本地 Minecraft 知识库（原版机制、模组、教程、光影、资源包），返回带来源的片段。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索问题或关键词"},
                "top_k": {"type": "integer", "description": "返回条数，默认 6"},
                "doc_type": {"type": "string", "description": "可选，限定 wiki/mod/tutorial/shader/resourcepack/modpack/item"},
            },
            "required": ["query"],
        },
    },
    "fetch_wiki_page": {
        "fn": fetch_wiki_page,
        "description": "按标题抓取 Minecraft 中文 Wiki 的正文纯文本（知识库没覆盖时用）。",
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "页面标题，如 红石中继器"}},
            "required": ["title"],
        },
    },
    "list_game_versions": {
        "fn": list_game_versions,
        "description": "列出 Minecraft 最近的正式版本号与发布日期。",
        "parameters": {
            "type": "object",
            "properties": {"release_only": {"type": "boolean"}, "limit": {"type": "integer"}},
        },
    },
    "check_mod_compat": {
        "fn": check_mod_compat,
        "description": "查某个模组/光影在指定 Minecraft 版本与加载器下是否兼容。",
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Modrinth slug 或 project id，如 sodium"},
                "game_version": {"type": "string", "description": "如 1.21.1"},
                "loader": {"type": "string", "description": "fabric / forge / neoforge / quilt"},
            },
            "required": ["project"],
        },
    },
}


def schemas() -> list[dict]:
    """给 LLM function calling 用的 schema 列表。"""
    return [
        {"type": "function", "function": {"name": name, "description": spec["description"], "parameters": spec["parameters"]}}
        for name, spec in TOOLS.items()
    ]


def call(name: str, arguments: dict | str | None = None) -> dict:
    spec = TOOLS.get(name)
    if spec is None:
        return {"ok": False, "error": f"未知工具：{name}"}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            return {"ok": False, "error": f"参数不是合法 JSON：{arguments[:120]}"}
    arguments = arguments or {}
    try:
        return spec["fn"](**arguments)
    except TypeError as exc:
        return {"ok": False, "error": f"参数不匹配：{exc}"}
    except Exception as exc:  # 工具内部异常不往上抛，交给 Agent 决定怎么回
        logger.warning("工具 %s 执行失败：%s", name, exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
