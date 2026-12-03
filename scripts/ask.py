"""端到端问答：milvus-hybrid 检索 → 拼上下文 → LLM 生成带引用答案。

    python scripts/ask.py "红石中继器怎么调延迟？"
    python scripts/ask.py "工业时代2 的电力怎么存" --top 6 --show-context
    python scripts/ask.py --interactive

检索侧固定用生产形态：Milvus 出稠密一路、sqlite FTS 出词法一路，RRF 融合；
命中块的正文从 sqlite 的 chunks 表取（Milvus 里只存元数据，不重复存正文）。
生成侧走 OpenAI 兼容的 /chat/completions，默认 DeepSeek，可用 --provider dashscope 换百炼。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from base.config import config  # noqa: E402
from base.logger import logger  # noqa: E402
from embed.client import EmbeddingClient, EmbeddingError  # noqa: E402
from llm.chat import PROVIDERS, ChatClient, ChatError  # noqa: E402
from retrieve import fts as fts_module  # noqa: E402
from retrieve import hybrid  # noqa: E402
from retrieve.pipeline import (  # noqa: E402
    RetrieveOptions,
    attach_texts,
    expand_parents,
    hybrid_retrieve,
    multi_retrieve,
)
from store.milvus import MilvusError, MilvusStore  # noqa: E402

CITATION_RE = re.compile(r"\[(\d{1,2})\]")


def _build_reranker(args):
    """按需构造重排器；``--rerank-pool 0`` 时返回 None，走纯 RRF。"""
    pool = getattr(args, "rerank_pool", 0)
    if not pool:
        return None
    from rerank.client import DashScopeReranker, LLMReranker

    provider = getattr(args, "rerank_provider", "dashscope")
    if provider == "llm":
        from llm.chat import ChatClient

        if args.rerank_llm_provider == "deepseek":
            key = os.environ.get("DEEPSEEK_API_KEY", "")
            model = args.rerank_model or "deepseek-chat"
        else:
            key = os.environ.get("DASHSCOPE_API_KEY", "")
            model = args.rerank_model or "qwen-plus"
        chat = ChatClient(provider=args.rerank_llm_provider, api_key=key, model=model)
        return LLMReranker(chat, max_candidates=pool, snippet_chars=args.rerank_snippet)

    key = os.environ.get("MC_RAG_RERANK_KEY") or os.environ.get("DASHSCOPE_API_KEY", "")
    return DashScopeReranker(key, model=args.rerank_model or "gte-rerank-v2")


def _sparse_hits(question, args):
    """bge-m3 稀疏那一路；没开 ``--use-sparse`` 或服务/索引不可用时返回 None（静默降级）。"""
    if not getattr(args, "use_sparse", False):
        return None
    from retrieve.sparse import SparseClient, SparseError, SparseIndex

    try:
        weights = SparseClient(getattr(args, "sparse_url", "")).encode(question)
        if not weights:
            return None
        index = SparseIndex(getattr(args, "sparse_db", ""))
        return index.search(weights, limit=args.candidates, fts_db=args.fts_db)
    except SparseError as exc:
        logger.warning("稀疏检索跳过：%s", exc)
        return None
    except Exception as exc:  # noqa: BLE001 - 可选路径，不能拖垮主链路
        logger.warning("稀疏检索异常，跳过：%s", exc)
        return None

SYSTEM_PROMPT = """你是 Minecraft 知识助手，只能依据下面提供的「资料片段」回答问题。

要求：
1. 只用资料片段里的事实回答，不要凭记忆补充片段中没有的内容；
2. 每句关键结论后面用 [编号] 标注来源，编号对应片段序号，可以连续标注多个，例如 [1][3]；
3. 如果资料片段不足以回答，直接说明"现有资料不足以回答这个问题"，并指出缺什么，不要编造；
4. 用简体中文回答，结构清晰：先给结论，再分点说明细节；涉及数值、合成配方、版本差异时照抄片段原文；
5. 不要输出"根据资料片段"这类套话，直接答题。"""

USER_TEMPLATE = """资料片段：

{context}

问题：{question}"""

# 意图门判定为"非专业"时用的提示词：不检索，直接回答并引导回 Minecraft 话题
CHITCHAT_PROMPT = """你是一个 Minecraft 知识助手。用户这句话不属于 Minecraft 游戏知识问题
（可能是打招呼、闲聊、问别的游戏或别的技术栈）。

要求：
1. 如果是打招呼或闲聊，用一两句话友好回应；
2. 如果问的是别的领域，简短说明你只负责 Minecraft 相关的玩法、红石、模组、光影、教程问题，
   并举例说明可以怎么问（例如"红石中继器怎么调延迟""IC2 的电力怎么存"）；
3. 不要编造 Minecraft 知识，不要输出 [1] 这类引用编号；
4. 用简体中文，不超过 120 字。"""


# ---------------------------------------------------------------------------
# 上下文与提示词
# ---------------------------------------------------------------------------
def build_context(hits: list[dict], max_chars: int, max_total_chars: int) -> tuple[str, list[dict]]:
    """把命中块编成 ``[1] …`` 形式，返回 (上下文文本, 实际使用的来源列表)。"""
    blocks: list[str] = []
    sources: list[dict] = []
    used = 0
    for hit in hits:
        text = (hit.get("text") or "").strip()
        if not text:
            continue
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "…"
        index = len(sources) + 1
        header = f"[{index}] {hit.get('title', '')}"
        if hit.get("heading_text"):
            header += f" › {hit['heading_text']}"
        header += f"（{hit.get('doc_type', '')}）"
        block = f"{header}\n{text}"
        if used + len(block) > max_total_chars and sources:
            break
        used += len(block)
        blocks.append(block)
        sources.append(
            {
                "index": index,
                "chunk_id": hit.get("chunk_id", ""),
                "doc_id": hit.get("doc_id", ""),
                "doc_type": hit.get("doc_type", ""),
                "title": hit.get("title", ""),
                "heading_text": hit.get("heading_text", ""),
                "url": hit.get("url", ""),
                "score": round(float(hit.get("score") or 0.0), 6),
                # 正文也带上：答案级评测（scripts/eval_answers.py）要把片段喂给裁判
                "text": text,
            }
        )
    return "\n\n---\n\n".join(blocks), sources


def parse_citations(answer: str, sources: list[dict]) -> tuple[list[dict], list[str]]:
    """抽出答案里用到的 [n]（保留首次出现顺序），并返回未被引用的编号。"""
    order: list[int] = []
    for match in CITATION_RE.finditer(answer):
        num = int(match.group(1))
        if 1 <= num <= len(sources) and num not in order:
            order.append(num)
    cited = [sources[num - 1] for num in order]
    unused = [str(s["index"]) for s in sources if s["index"] not in order]
    return cited, unused


# ---------------------------------------------------------------------------
# 缓存（Redis 可选，连不上就跳过）
# ---------------------------------------------------------------------------
def _cache_get(key: str) -> list[dict] | None:
    try:
        from store.redis import RedisClient

        with RedisClient(port=int(os.environ.get("MC_RAG_REDIS_PORT", "6379")),
                         password=os.environ.get("MC_RAG_REDIS_PASSWORD", "123456")) as redis:
            raw = redis.get(key)
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001 - 缓存是尽力而为
        return None


def _cache_set(key: str, hits: list[dict], ttl: int = 600) -> None:
    try:
        from store.redis import RedisClient

        with RedisClient(port=int(os.environ.get("MC_RAG_REDIS_PORT", "6379")),
                         password=os.environ.get("MC_RAG_REDIS_PASSWORD", "123456")) as redis:
            redis.set(key, json.dumps(hits, ensure_ascii=False), ex=ttl)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _make_chat(args) -> ChatClient:
    """按命令行参数构造对话客户端（意图门与正常问答共用）。"""
    return ChatClient(
        provider=args.provider,
        api_key=args.api_key,
        base_url=args.base_url,
        model=args.model,
        temperature=args.temperature,
    )


def answer_question(question: str, args, embed: EmbeddingClient, store: MilvusStore) -> dict:
    # 意图门：非专业问题（闲聊/别的领域）直接回答，不进检索，省一次向量化 + 两次召回
    intent = None
    if getattr(args, "intent_gate", False):
        from llm.intent import IntentClient, IntentError, has_mc_term

        client = IntentClient(getattr(args, "intent_url", "") or os.environ.get(
            "MC_RAG_INTENT_URL", "http://127.0.0.1:8102"))
        try:
            intent = client.classify(question)
        except IntentError as exc:
            logger.warning("意图服务不可用，跳过意图门：%s", exc)
        # 领域词表兜底：分类器把英文专名问句误判成闲聊时，仍然放进 RAG
        if intent:
            intent["override"] = has_mc_term(question)
        if (intent and intent.get("label") == 0 and not intent["override"]
                and float(intent.get("score") or 0) >= args.intent_threshold):
            messages = [
                {"role": "system", "content": CHITCHAT_PROMPT},
                {"role": "user", "content": question},
            ]
            result = {"question": question, "context": "", "sources": [], "messages": messages,
                      "intent": intent, "gate": "chitchat"}
            if args.dry_run:
                return result
            reply = _make_chat(args).chat(messages, max_tokens=args.max_tokens)
            result.update({
                "answer": reply["text"],
                "cited": [],
                "unused_citations": [],
                "usage": reply["usage"],
                "model": reply["model"],
                "finish_reason": reply["finish_reason"],
            })
            return result

    # FQA 层：问答库里"近似重复的提问"直接给答案，省一次召回 + 生成
    # 阈值默认 0.92，宁可不命中也不答错题（实测 0.80 附近就开始问错东西）
    fqa_hit = None
    if getattr(args, "fqa", False):
        try:
            from retrieve.fqa import FqaIndex

            fqa_index = FqaIndex(
                store,
                getattr(args, "fqa_collection", "") or os.environ.get("MC_RAG_FQA_COLLECTION", "mc_fqa"),
                threshold=getattr(args, "fqa_threshold", 0.92),
            )
            if fqa_index.available():
                fqa_hit = fqa_index.search(embed.embed([question])[0])
        except Exception as exc:  # noqa: BLE001 - 问答库不可用时退回 RAG
            logger.warning("FQA 检索失败，改用 RAG：%s", exc)

    if fqa_hit:
        result = {
            "question": question,
            "context": "",
            "sources": [fqa_hit.to_source()],
            "gate": "fqa",
            "fqa": {
                "fqa_id": fqa_hit.fqa_id,
                "score": fqa_hit.score,
                "matched_question": fqa_hit.question,
            },
            "answer": fqa_hit.answer,
            "cited": [fqa_hit.to_source()],
            "unused_citations": [],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "model": "fqa",
            "finish_reason": "stop",
        }
        if intent:
            result["intent"] = intent
        return result

    cache_key = ""
    hits: list[dict] | None = None
    plan = None
    strategy = (getattr(args, "strategy", "direct") or "direct").lower()
    if not args.no_cache:
        from store.redis import RedisClient

        cache_key = RedisClient.cache_key("ask", question, str(args.top), args.doc_type or "",
                                          args.collection, strategy)
        hits = _cache_get(cache_key)

    # 空列表也当作未命中：缓存里可能躺着上一次失败留下的 []，不能拿它短路检索
    if not hits:
        options = RetrieveOptions(
            collection=args.collection,
            fts_db=args.fts_db,
            candidates=args.candidates,
            top=args.top,
            doc_type=args.doc_type,
            max_per_doc=args.max_per_doc,
            rerank_pool=args.rerank_pool,
            rerank_blend=args.rerank_blend,
            extra={"sparse_weight": getattr(args, "sparse_weight", 1.2)},
        )
        if strategy != "direct":
            # 查询改写要用对话模型；没有 key 时 plan() 内部会退回 direct
            from retrieve import query as query_planner

            plan = query_planner.plan(
                question, _make_chat(args), strategy=strategy,
                extra_weight=getattr(args, "strategy_weight", 0.4),
            )
        sparse_hits = _sparse_hits(question, args)
        hits = multi_retrieve(question, embed, store, options, _build_reranker(args),
                              plan=plan, sparse_hits=sparse_hits)
        if hits:
            attach_texts(hits, args.fts_db)
            if not args.no_cache:
                _cache_set(cache_key, hits)
    elif any("text" not in hit for hit in hits):
        attach_texts(hits, args.fts_db)

    # 子块 → 父块（整节）：同一小节只留一份，避免上下文被相邻块切碎
    if getattr(args, "parent_expand", False) and hits:
        try:
            hits = expand_parents(hits, args.parents_db, max_chars=args.parent_chars)
        except Exception as exc:  # noqa: BLE001 - 父块索引缺失时退化为块级，不影响问答
            logger.warning("父块回填失败，改用块级上下文：%s", exc)

    context, sources = build_context(hits, args.max_chunk_chars, args.max_context_chars)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_TEMPLATE.format(context=context or "（没有检索到相关内容）", question=question)},
    ]
    result = {"question": question, "context": context, "sources": sources, "messages": messages}
    if intent:
        result["intent"] = intent
    if plan is not None:
        result["plan"] = plan.as_dict()

    if args.dry_run:
        return result

    reply = _make_chat(args).chat(messages, max_tokens=args.max_tokens)
    cited, unused = parse_citations(reply["text"], sources)
    result.update(
        {
            "answer": reply["text"],
            "cited": cited,
            "unused_citations": unused,
            "usage": reply["usage"],
            "model": reply["model"],
            "finish_reason": reply["finish_reason"],
        }
    )
    return result


def print_result(result: dict, args) -> None:
    if args.json:
        payload = {key: value for key, value in result.items() if key != "messages"}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print(f"\n问题：{result['question']}\n")
    print(result.get("answer") or "（dry-run：没有调用 LLM）\n")
    if result.get("cited"):
        print("\n引用来源：")
        for src in result["cited"]:
            path = f" › {src['heading_text']}" if src["heading_text"] else ""
            print(f"  [{src['index']}] {src['title']}{path}  ({src['doc_type']})")
            if src["url"]:
                print(f"      {src['url']}")
    if args.show_context:
        print("\n--- 送进模型的上下文 ---\n")
        print(result["context"] or "（空）")
    if args.show_context and result.get("usage"):
        print(f"\n消耗：{result['usage'].get('total_tokens', '?')} tokens")


def build_parser() -> argparse.ArgumentParser:
    """命令行参数表；服务层（serve/service.py）复用同一套默认值。"""
    parser = argparse.ArgumentParser(description="MC_RAG 端到端问答（检索 + 生成 + 引用）")
    parser.add_argument("question", nargs="?", help="问题；省略则进入 --interactive")
    parser.add_argument("--top", type=int, default=6, help="送进上下文的片段数")
    parser.add_argument("--candidates", type=int, default=30, help="每一路先召回多少条再融合")
    parser.add_argument("--max-per-doc", type=int, default=2, help="同一文档最多取几块")
    parser.add_argument("--rerank-pool", type=int, default=0, help="先取前 N 篇文档做重排（0 = 不重排）")
    parser.add_argument(
        "--rerank-provider", choices=("local", "dashscope", "llm"), default="local", help="dashscope=gte-rerank，llm=对话模型 listwise"
    )
    parser.add_argument("--rerank-llm-provider", choices=("deepseek", "dashscope"), default="deepseek")
    parser.add_argument("--rerank-model", default="", help="重排模型；默认 dashscope→gte-rerank-v2、llm→deepseek-chat")
    parser.add_argument("--rerank-blend", type=float, default=0.4, help="重排分与 RRF 名次的加权（1=只信重排）")
    parser.add_argument("--rerank-snippet", type=int, default=700, help="llm 重排每条候选截多少字")
    parser.add_argument("--max-chunk-chars", type=int, default=1200, help="单块正文截断长度")
    parser.add_argument("--max-context-chars", type=int, default=9000, help="整个上下文的字数上限")
    parser.add_argument("--parent-expand", dest="parent_expand", action="store_true", default=False,
                        help="把命中的子块扩展成整节（默认关闭：实测答案级指标无提升，见 README）")
    parser.add_argument("--no-parent-expand", dest="parent_expand", action="store_false",
                        help="只用 500 字子块，不扩展到父块（默认）")
    parser.add_argument("--parents-db", default=os.path.join(config.DATA_DIR, "parents.sqlite3"),
                        help="父块索引（scripts/build_parents.py 生成）")
    parser.add_argument("--parent-chars", type=int, default=2400, help="父块正文截断上限")
    parser.add_argument("--doc-type", default="", help="只检索某类内容（wiki/mod/tutorial/...）")
    parser.add_argument(
        "--strategy", choices=("direct", "hyde", "subquery", "backtrack", "auto"), default="direct",
        help="查询策略：direct=原样；hyde=先写假答案再检索；subquery=拆子问题；backtrack=上位问题；auto=按问句长度自动选",
    )
    parser.add_argument("--strategy-weight", type=float, default=0.4,
                        help="改写出来的 query 在融合里的权重（0.3~0.4：补召回但不抢头部）")
    parser.add_argument("--use-sparse", action="store_true",
                        help="加上 bge-m3 稀疏那一路（需要 data/sparse.sqlite3 和 8100 的 /sparse）")
    parser.add_argument("--sparse-url", default=os.environ.get("MC_RAG_SPARSE_URL", "http://127.0.0.1:8100/sparse"))
    parser.add_argument("--sparse-db", default=os.path.join(config.DATA_DIR, "sparse.sqlite3"))
    parser.add_argument("--sparse-weight", type=float, default=1.2, help="稀疏那一路在 RRF 里的权重")
    parser.add_argument("--collection", default="mc_chunks")
    parser.add_argument("--milvus-uri", default=os.environ.get("MC_RAG_MILVUS_URI", "http://127.0.0.1:19530"))
    parser.add_argument("--milvus-db", default=os.environ.get("MC_RAG_MILVUS_DB", "default"))
    parser.add_argument("--fts-db", default=os.path.join(config.DATA_DIR, "fts.sqlite3"))
    parser.add_argument("--embed-base-url", default=os.environ.get(
        "MC_RAG_EMBED_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
    parser.add_argument("--embed-model", default=os.environ.get("MC_RAG_EMBED_MODEL", "text-embedding-v4"))
    parser.add_argument("--embed-key", default="", help="默认读 MC_RAG_EMBED_KEY / DASHSCOPE_API_KEY")
    parser.add_argument("--provider", choices=tuple(PROVIDERS), default=os.environ.get("MC_RAG_LLM_PROVIDER", "deepseek"))
    parser.add_argument("--model", default=os.environ.get("MC_RAG_LLM_MODEL", ""), help="默认取 provider 的预设")
    parser.add_argument("--base-url", default=os.environ.get("MC_RAG_LLM_BASE_URL", ""))
    parser.add_argument("--api-key", default="", help="默认读 provider 对应的环境变量")
    parser.add_argument("--temperature", type=float, default=float(os.environ.get("MC_RAG_LLM_TEMPERATURE", "0.2")))
    parser.add_argument("--max-tokens", type=int, default=1500)
    parser.add_argument("--no-cache", action="store_true", help="不读写 Redis 缓存")
    parser.add_argument("--intent-gate", action="store_true",
                        help="先过意图分类（scripts/serve_local_intent.py），非专业问题直接回答不检索")
    parser.add_argument("--intent-threshold", type=float, default=0.6, help="判为非专业所需的最低置信度")
    parser.add_argument("--intent-url", default=os.environ.get("MC_RAG_INTENT_URL", "http://127.0.0.1:8102"))
    parser.add_argument("--fqa", action="store_true",
                        help="先查 FQA 问答库（Milvus mc_fqa），近似重复的提问直接给答案")
    parser.add_argument("--fqa-threshold", type=float,
                        default=float(os.environ.get("MC_RAG_FQA_THRESHOLD", "0.92")),
                        help="问答库里 top1 相似度要过这个阈值才直答（低于它交回 RAG）")
    parser.add_argument("--fqa-collection", default=os.environ.get("MC_RAG_FQA_COLLECTION", "mc_fqa"))
    parser.add_argument("--dry-run", action="store_true", help="只检索并打印提示词，不调用 LLM")
    parser.add_argument("--show-context", action="store_true", help="打印送进模型的上下文")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument("--interactive", "-i", action="store_true", help="交互式连续提问")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if not args.question and not args.interactive:
        parser.error("需要一个问题，或加 --interactive")

    try:
        embed_key = args.embed_key or os.environ.get("MC_RAG_EMBED_KEY") or os.environ.get("DASHSCOPE_API_KEY", "")
        if not embed_key:
            logger.error("没有 embedding key：请设置 MC_RAG_EMBED_KEY / DASHSCOPE_API_KEY，或用 --embed-key 传入")
            return 2
        embed = EmbeddingClient(base_url=args.embed_base_url, model=args.embed_model, api_key=embed_key)
        store = MilvusStore(args.milvus_uri, db_name=args.milvus_db)
        store.count(args.collection)  # 早失败：集合不存在时给出清晰报错
    except (EmbeddingError, MilvusError) as exc:
        logger.error("初始化失败：%s", exc)
        return 2

    def once(question: str) -> int:
        try:
            result = answer_question(question, args, embed, store)
        except ChatError as exc:
            logger.error("生成失败：%s", exc)
            return 3
        except (EmbeddingError, MilvusError) as exc:
            logger.error("检索失败：%s", exc)
            return 4
        print_result(result, args)
        return 0

    if args.interactive:
        print("输入问题（空行或 Ctrl-C 退出）")
        while True:
            try:
                question = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not question:
                break
            once(question)
        return 0
    return once(args.question)


if __name__ == "__main__":
    raise SystemExit(main())
