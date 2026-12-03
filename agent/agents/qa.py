"""QA Agent 的状态图：招呼语模板 → FQA 直答 → 意图门 → 检索 → 置信度分档 → 拼提示词。

图只负责"走哪条路"，模型调用留在图外（server/cli 拿到 messages 再流式生成），
这样 HTTP 层可以边生成边推 SSE，而 CLI 也能一次性拿全文。

    question ──► guard_smalltalk ──命中──► END(gate=smalltalk, 模板答案)
                        │未命中
                        ▼
                   guard_fqa ──命中──► END(gate=fqa, answer 已就绪)
                        │未命中
                        ▼
                   route_intent ──闲聊──► END(gate=chitchat, messages 待生成)
                        │专业
                        ▼
                     retrieve ──► assess ──低置信──► low_fallback ──► END(gate=low)
                                     │高/中
                                     ▼
                                build_prompt ──► END(gate=rag, messages 待生成)
"""

from __future__ import annotations

import logging

from agent import config, pending
from agent.runtime import END, Graph
from agent.tools import milvus_store, search_kb

logger = logging.getLogger("MC_RAG")

SYSTEM_RAG = """你是 Minecraft 知识助手（MC_RAG）。规则：
1. 只依据【资料】回答，不要编造版本号、数值、配方；资料没写就说"现有资料不足以回答"。
2. 每句结论后标引用编号，如 [1]、[2][3]，编号对应【资料】里的序号。
3. 用简体中文，先给结论再给原因；涉及步骤用有序列表；能用表格对比就用表格。
4. 如果资料之间矛盾，说明"不同来源说法不一致"，并分别标注。
5. 不讨论与本问题无关的内容，不复述规则本身。"""

SYSTEM_CHITCHAT = """你是 Minecraft 知识助手（MC_RAG）。这次用户没有在问 Minecraft 的技术问题。
用一两句话友好回应，并说明你主要回答 Minecraft 相关问题（可以举 2 个例子），不要编造知识。
回答控制在 120 字以内，不要使用引用编号。"""

USER_TEMPLATE = """【资料】
{context}

【问题】
{question}

请依据资料作答，每个结论都标引用编号；资料不足时直接说明。"""


def _top_score(hits: list[dict]) -> float:
    """取最高稠密相似度。工具层返回的 ``score`` 就是稠密余弦，图内命中则是 ``dense_score``。"""
    best = 0.0
    for hit in hits:
        score = float(hit.get("dense_score") or hit.get("score") or 0.0)
        if score > best:
            best = score
    return best


def build_context(hits: list[dict], max_chunk_chars: int = 0, max_total_chars: int = 0) -> tuple[str, list[dict]]:
    """把命中拼成带编号的资料块，同时返回 sources（与编号一一对应）。"""
    limit_chunk = max_chunk_chars or config.MAX_CHUNK_CHARS
    limit_total = max_total_chars or config.MAX_CONTEXT_CHARS
    blocks: list[str] = []
    sources: list[dict] = []
    used = 0
    for index, hit in enumerate(hits, start=1):
        text = (hit.get("text") or "").strip()
        if not text:
            continue
        if len(text) > limit_chunk:
            text = text[:limit_chunk].rstrip() + "…"
        header = f"[{index}] {hit.get('title', '')}"
        heading = hit.get("heading_text") or ""
        if heading:
            header += f" › {heading}"
        header += f"（{hit.get('doc_type', '')}）"
        block = f"{header}\n{text}"
        if used + len(block) > limit_total:
            break
        blocks.append(block)
        used += len(block)
        sources.append(
            {
                "index": index,
                "doc_id": hit.get("doc_id", ""),
                "chunk_id": hit.get("chunk_id", ""),
                "title": hit.get("title", ""),
                "heading_text": heading,
                "doc_type": hit.get("doc_type", ""),
                "url": hit.get("url", ""),
                "chars": len(text),
                "score": round(float(hit.get("dense_score") or hit.get("score") or 0.0), 4),
            }
        )
    return "\n\n".join(blocks), sources


class QAAgent:
    def __init__(self, embed, store=None, memory=None, intent_client=None, fqa_index=None, use_fqa=None) -> None:
        self.embed = embed
        self.store = store
        self.memory = memory
        self.intent_client = intent_client
        self.fqa_index = fqa_index
        self.use_fqa = config.USE_FQA if use_fqa is None else use_fqa
        self.graph = self._build()

    # ---- 节点 -------------------------------------------------------------
    def _guard_smalltalk(self, state: dict) -> dict:
        """招呼语/感谢/道别/自我介绍：命中就套模板，既不查库也不调模型。"""
        from agent import smalltalk

        hit = smalltalk.reply(state["question"])
        if not hit:
            return {"smalltalk": None}
        return {
            "smalltalk": hit["category"],
            "answer": hit["text"],
            "sources": [],
            "confidence": 1.0,
            "level": "high",
        }

    def _guard_fqa(self, state: dict) -> dict:
        if not self.use_fqa or self.fqa_index is None:
            return {"fqa": None}
        if state.get("_fqa_ready"):
            # 调用方（ASGI 版）已经在协程里异步查过 FQA 了，这里只做类型还原
            raw = state.get("_fqa_hit")
            if not raw:
                return {"fqa": None}
            try:
                from retrieve.fqa import FqaHit

                return {"fqa": FqaHit(**raw)}
            except Exception as exc:
                logger.warning("预取 FQA 结果无法还原：%s", exc)
                return {"fqa": None}
        try:
            if not self.fqa_index.available():
                return {"fqa": None}
            vector = self.embed.embed([state["question"]])[0]
            hit = self.fqa_index.search(vector)
        except Exception as exc:  # FQA 只是加速通道，出问题就回退到 RAG
            logger.warning("FQA 查询失败，回退 RAG：%s", exc)
            return {"fqa": None}
        return {"fqa": hit}

    def _route_intent(self, state: dict) -> dict:
        from llm.intent import has_mc_term

        question = state["question"]
        override = has_mc_term(question)
        if override:
            return {"intent": {"label": 1, "score": 1.0, "override": True}}
        if self.intent_client is None:
            return {"intent": {"label": 1, "score": 0.0, "override": False}}
        try:
            info = self.intent_client.classify(question)
        except Exception as exc:
            logger.warning("意图分类失败，按专业问题处理：%s", exc)
            return {"intent": {"label": 1, "score": 0.0, "override": False}}
        info["override"] = False
        return {"intent": info}

    def _retrieve(self, state: dict) -> dict:
        if state.get("_prefetched"):
            # 调用方已经把检索做完了（ASGI 版在协程里用 async_retrieval 做的），别再查一遍
            return {"retrieve_ms": state.get("retrieve_ms", 0.0)}
        result = search_kb(state["question"], top_k=state.get("top_k") or config.TOP_K, doc_type=state.get("doc_type") or "")
        return {"hits": result.get("hits") or [], "retrieve_ms": result.get("ms", 0.0), "retrieve_error": result.get("error", "")}

    def _assess(self, state: dict) -> dict:
        hits = state.get("hits") or []
        score = _top_score(hits)
        if not hits:
            level = "low"
        elif score >= config.CONF_HIGH:
            level = "high"
        elif score >= config.CONF_MID:
            level = "mid"
        else:
            level = "low"
        return {"confidence": round(score, 4), "level": level, "hit_count": len(hits)}

    def _low_fallback(self, state: dict) -> dict:
        hits = state.get("hits") or []
        titles = []
        for hit in hits[:3]:
            title = hit.get("title") or ""
            if title and title not in titles:
                titles.append(title)
        hint = "、".join(titles)
        answer = "现有资料不足以可靠回答这个问题。"
        if hint:
            answer += f"知识库里只有这些相关页面：{hint}，但内容和问题对不上。"
        answer += "可以换一种说法再问，或提供更具体的信息（游戏版本、模组名、报错日志）。"
        record = pending.enqueue(
            state["question"],
            reason="low_confidence",
            confidence=state.get("confidence", 0.0),
            best_doc_id=(hits[0].get("doc_id") if hits else ""),
            session_id=state.get("session_id", ""),
        )
        return {"answer": answer, "sources": [], "pending": record}
        # 说明：这里返回 answer 而不是 messages，因为不希望在"没资料"时再让模型编

    def _build_prompt(self, state: dict) -> dict:
        context, sources = build_context(state.get("hits") or [])
        messages = [{"role": "system", "content": SYSTEM_RAG}]
        if self.memory is not None and state.get("session_id"):
            messages.extend(self.memory.to_messages(state["session_id"], limit=config.HISTORY_LIMIT))
        messages.append({"role": "user", "content": USER_TEMPLATE.format(context=context or "（无）", question=state["question"])})
        return {"context": context, "sources": sources, "messages": messages}

    def _chitchat_prompt(self, state: dict) -> dict:
        messages = [{"role": "system", "content": SYSTEM_CHITCHAT}]
        messages.append({"role": "user", "content": state["question"]})
        return {"messages": messages, "sources": [], "context": ""}

    # ---- 路由 -------------------------------------------------------------
    @staticmethod
    def _after_smalltalk(state: dict) -> str:
        return "smalltalk" if state.get("smalltalk") else "guard_fqa"

    @staticmethod
    def _after_guard(state: dict) -> str:
        return "fqa" if state.get("fqa") else "rag"

    @staticmethod
    def _after_intent(state: dict) -> str:
        intent = state.get("intent") or {}
        label = intent.get("label")
        score = float(intent.get("score") or 0.0)
        if label == 0 and not intent.get("override") and score >= config.INTENT_THRESHOLD:
            return "chitchat"
        return "rag"

    @staticmethod
    def _after_assess(state: dict) -> str:
        return "low" if state.get("level") == "low" else "answer"

    # ---- 建图 -------------------------------------------------------------
    def _build(self) -> Graph:
        graph = Graph("qa", max_steps=10)
        graph.add_node("guard_smalltalk", self._guard_smalltalk)
        graph.add_node("guard_fqa", self._guard_fqa)
        graph.add_node("route_intent", self._route_intent)
        graph.add_node("retrieve", self._retrieve)
        graph.add_node("assess", self._assess)
        graph.add_node("build_prompt", self._build_prompt)
        graph.add_node("chitchat_prompt", self._chitchat_prompt)
        graph.add_node("low_fallback", self._low_fallback)

        graph.set_entry("guard_smalltalk")
        graph.add_conditional("guard_smalltalk", self._after_smalltalk,
                              {"smalltalk": END, "guard_fqa": "guard_fqa"})
        graph.add_conditional("guard_fqa", self._after_guard, {"fqa": END, "rag": "route_intent"})
        graph.add_conditional("route_intent", self._after_intent, {"chitchat": "chitchat_prompt", "rag": "retrieve"})
        graph.add_edge("retrieve", "assess")
        graph.add_conditional("assess", self._after_assess, {"low": "low_fallback", "answer": "build_prompt"})
        graph.add_edge("low_fallback", END)
        graph.add_edge("build_prompt", END)
        graph.add_edge("chitchat_prompt", END)
        return graph

    # ---- 对外 -------------------------------------------------------------
    def run(
        self,
        question: str,
        session_id: str = "",
        top_k: int = 0,
        doc_type: str = "",
        hits: list[dict] | None = None,
        retrieve_ms: float = 0.0,
        fqa_hit: dict | None = None,
    ) -> dict:
        question = (question or "").strip()
        if not question:
            raise ValueError("问题为空")

        state: dict = {"question": question, "session_id": session_id, "top_k": top_k, "doc_type": doc_type}
        if fqa_hit is not None:
            # FQA 也在外面异步查过了（命中返回 dict，未命中传 {} 表示"查过但没中"）
            state.update({"_fqa_ready": True, "_fqa_hit": fqa_hit})
        if hits is not None:
            # 检索已经在外面做完了（见 agent/asgi_app.py 的异步流式路径）：只跳过检索这一跳，
            # 后面的置信度评估、低置信兜底、拼上下文、生成都照旧走图。
            state.update({"hits": hits, "retrieve_ms": retrieve_ms, "_prefetched": True})
        state = self.graph.run(state)

        if state.get("smalltalk"):
            # 招呼语模板直答：没检索、没调模型，几毫秒返回
            return {
                "gate": "smalltalk",
                "answer": state.get("answer"),
                "messages": None,
                "sources": [],
                "confidence": 1.0,
                "level": "high",
                "intent": state.get("intent"),
                "trace": state.get("trace", []),
                "pending": None,
            }

        fqa = state.get("fqa")
        if fqa is not None:
            return {
                "gate": "fqa",
                "answer": fqa.answer,
                "messages": None,
                "sources": [fqa.to_source()],
                "confidence": round(float(fqa.score), 4),
                "intent": state.get("intent"),
                "trace": state.get("trace", []),
                "pending": None,
            }

        intent = state.get("intent") or {}
        if "messages" in state and state.get("sources") == [] and not state.get("hits"):
            gate = "chitchat"
        else:
            gate = "rag"

        level = state.get("level", "")
        if state.get("answer") and gate == "rag":
            gate = "low"

        return {
            "gate": gate,
            "answer": state.get("answer"),
            "messages": state.get("messages"),
            "sources": state.get("sources") or [],
            "context": state.get("context", ""),
            "confidence": state.get("confidence", 0.0),
            "level": level,
            "intent": intent,
            "retrieve_ms": state.get("retrieve_ms", 0.0),
            "hit_count": state.get("hit_count", 0),
            "trace": state.get("trace", []),
            "pending": state.get("pending"),
        }
