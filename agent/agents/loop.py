"""工具自主调用循环（ReAct 风格，但用原生 function calling）。

和 `agent/agents/qa.py` 的区别：

- QA 图是**固定流程**：先查问答库、再判意图、再检索、再看置信度；每一步都是我们设计好的。
- 这个循环是**模型自己决定**：要不要查知识库、要不要去 Modrinth 核对版本、要不要抓 wiki 页面，
  调几次、按什么顺序调，全由模型在 `tool_calls` 里说。

什么时候用哪个：意图明确、只需"查一下再答"的用 QA（快、稳、可评测）；需要交叉核对
（比如"这模组在 1.21.1 能用吗 + 它到底优化了什么"要同时查兼容性和查知识库）才用循环。

约束：
- 最多 `max_steps` 轮工具调用，超了就逼模型用现有信息作答（防死循环 + 控成本）。
- 工具结果统一截断到 4000 字符再回灌，避免一次抓取把上下文撑爆。
- 每个工具调用都记进 `steps`，前端能显示"查了什么、拿到什么"。
"""

from __future__ import annotations

import json
import logging
import time

from agent import config, tools
from agent import llm

logger = logging.getLogger("MC_RAG")

SYSTEM = """你是 Minecraft 玩家助手，可以调用工具查资料。规则：

1. 需要事实（机制、配方、版本兼容、模组信息）时**先调工具**，不要凭记忆答。
2. 同一个问题不要重复调同一个工具、同样的参数；查不到就换关键词或换工具。
3. 回答只依据工具返回的内容；每条结论后用 [n] 标注它来自第 n 条检索结果（如果工具返回了片段）。
4. 工具没给出信息就说"现有资料不足以回答"，并说明还需要什么。
5. 简体中文，结论先行，必要时列步骤/表格。最多 6 句话讲完主干。
"""


def _summarize(result: dict, limit: int = 160) -> str:
    """给前端展示的一句话结果摘要。"""
    if not result:
        return "空结果"
    if result.get("ok") is False:
        return f"失败：{result.get('error') or '未知错误'}"
    if "hits" in result:
        return f"{result.get('count', len(result['hits']))} 条片段"
    if "supports" in result:
        sup = result["supports"]
        return f"兼容={sup.get('compatible')} 版本={len(sup.get('game_versions') or [])}"
    if "versions" in result:
        return f"{len(result['versions'])} 个版本"
    if "text" in result:
        return f"{result.get('chars', len(result.get('text') or ''))} 字正文"
    return "已返回"


class ToolLoop:
    def __init__(self, chat_client=None, tool_schemas: list[dict] | None = None):
        self._llm = chat_client
        self._schemas = tool_schemas if tool_schemas is not None else tools.schemas()

    def _client(self):
        if self._llm is None:
            self._llm = llm.make_client(temperature=0.2)
        return self._llm

    def run(
        self,
        question: str,
        history: list[dict] | None = None,
        max_steps: int = 4,
        max_tokens: int | None = None,
    ) -> dict:
        started = time.perf_counter()
        client = self._client()
        messages: list[dict] = [{"role": "system", "content": SYSTEM}]
        messages.extend(history or [])
        messages.append({"role": "user", "content": question})

        steps: list[dict] = []
        sources: list[dict] = []
        usage: dict = {}
        answer = ""
        hit_limit = False

        for round_index in range(max_steps):
            result = llm.chat_tools(
                messages,
                client=client,
                tools=self._schemas,
                max_tokens=max_tokens or config.LLM_MAX_TOKENS,
            )
            if result.get("usage"):
                usage = result["usage"]
            calls = result.get("tool_calls") or []
            if not calls:
                answer = (result.get("text") or "").strip()
                break

            # 把模型这一轮的"我要调这些工具"原样写回历史，否则下一轮它看不到自己调过什么
            messages.append(
                {
                    "role": "assistant",
                    "content": result.get("text") or "",
                    "tool_calls": calls,
                }
            )
            for call in calls:
                fn = (call.get("function") or {}).get("name") or ""
                raw_args = (call.get("function") or {}).get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    args = {}
                step_started = time.perf_counter()
                output = tools.call(fn, args)
                elapsed = round((time.perf_counter() - step_started) * 1000, 1)
                steps.append(
                    {
                        "round": round_index + 1,
                        "tool": fn,
                        "args": args,
                        "ok": bool(output.get("ok")) if isinstance(output, dict) else True,
                        "ms": elapsed,
                        "summary": _summarize(output if isinstance(output, dict) else {}),
                    }
                )
                # 检索片段顺手收进 sources，回答里的 [n] 才有东西可点
                if isinstance(output, dict) and output.get("hits"):
                    for hit in output["hits"]:
                        sources.append(
                            {
                                "index": len(sources) + 1,
                                "doc_id": hit.get("doc_id") or "",
                                "title": hit.get("title") or "",
                                "heading_text": hit.get("heading_text") or "",
                                "doc_type": hit.get("doc_type") or "",
                                "url": hit.get("url") or "",
                                "chars": hit.get("char_count") or 0,
                            }
                        )
                blob = json.dumps(output, ensure_ascii=False)
                if len(blob) > 4000:
                    blob = blob[:4000] + "…（截断）"
                messages.append({"role": "tool", "tool_call_id": call.get("id") or fn, "content": blob})
        else:
            # 跑满 max_steps 还在调工具：收手，让它拿现有信息回答
            hit_limit = True
            messages.append(
                {
                    "role": "user",
                    "content": "工具调用次数已到上限。请只根据上面已经拿到的结果作答；资料不够就直说缺什么。",
                }
            )
            final = llm.chat_text(messages, client=client, max_tokens=max_tokens or config.LLM_MAX_TOKENS)
            answer = (final.get("text") or "").strip()
            if final.get("usage"):
                usage = final["usage"]

        return {
            "question": question,
            "answer": answer or "（模型没有给出答案）",
            "steps": steps,
            "sources": sources,
            "usage": usage,
            "hit_limit": hit_limit,
            "tool_calls": len(steps),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "messages": messages,
        }
