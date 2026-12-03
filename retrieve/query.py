"""查询策略：直问 / HyDE / 子查询 / 回溯（参考模板里"策略选择"那一层）。

用户的问法常常和语料的写法对不上——"红石中继器怎么调延迟"在 wiki 里写的是
"用途 > 延迟信号"，"带不动光影怎么办"在页面里写的是"性能 / 配置要求"。
把同一个问题换成几种不同的说法再去检索，比死磕一个 query 的召回率高得多
（这也是 RAG-Fusion / Multi-Query 的常规做法）。

四种策略：

- ``direct``   原样检索，最便宜，也是基线；
- ``hyde``     让模型先写一段"假答案"，用假答案去检索（假答案的用词更接近语料）；
- ``subquery`` 把复合问题拆成 2~3 个子问题，各自检索后融合；
- ``backtrack`` 生成一个更宽泛的"上位问题"（step-back），避免被细节词带偏。

所有策略都**保留原始问题**这一路，新增的 query 只是加权补充——LLM 生成的问句质量
不稳定，一旦它跑偏，原始问题还能兜住召回。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

STRATEGIES = ("direct", "hyde", "subquery", "backtrack", "auto")

HYDE_PROMPT = (
    "你在帮 Minecraft 知识库做检索。请针对下面的问题写一段 80~150 字的中文说明，"
    "要求：像 Minecraft Wiki 或 MC百科词条的正文，直接给结论，多用术语（方块名、机制名、"
    "命令、模组专名），不要写\"根据资料\"这类话，不要编号，不要反问。只输出这段说明。"
)

SUBQUERY_PROMPT = (
    "把下面的问题拆成 2~3 个可以独立检索的子问题（各 30 字以内）。"
    "要求：每个子问题都指向同一主题，用词贴近 Minecraft 术语，不要编号以外的解释。"
    "每行一个，只输出子问题本身。"
)

BACKTRACK_PROMPT = (
    "把下面的问题抽象成一个更宽泛的检索问题（30 字以内），用于找到讲这个主题的页面。"
    "例如\"红石中继器怎么调延迟\"→\"红石中继器 用途\"；\"IC2 核电怎么搭\"→\"工业时代2 发电\"。"
    "只输出这一个问题，不要解释。"
)


@dataclass
class QueryPlan:
    strategy: str
    queries: list[tuple[str, float]] = field(default_factory=list)
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "strategy": self.strategy,
            "queries": [{"query": q, "weight": w} for q, w in self.queries],
            "note": self.note,
        }


def _clean_line(text: str) -> str:
    """模型偶尔会带上"1. "、引号、前后缀说明，这里统一洗掉。"""
    line = (text or "").strip().strip('"“”\'')
    line = re.sub(r"^\s*(?:[-*]|\d+[.、)])\s*", "", line)
    return line.strip()


def _lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in (text or "").splitlines():
        line = _clean_line(raw)
        if len(line) >= 4:
            out.append(line)
    return out


def _chat_text(chat, prompt: str, question: str, max_tokens: int = 320) -> str:
    reply = chat.chat(
        [{"role": "system", "content": prompt}, {"role": "user", "content": question}],
        temperature=0.0,
        max_tokens=max_tokens,
    )
    return (reply.get("text") or "").strip()


def needs_expansion(question: str) -> bool:
    """便宜的启发式：短问题（"红石中继器"）直接用 direct 更划算。"""
    if len(question) >= 18:
        return True
    return bool(re.search(r"(怎么|如何|为什么|区别|对比|和|与|还有|然后|之后)", question))


def plan(question: str, chat, strategy: str = "auto", max_sub: int = 3,
         extra_weight: float = 0.4) -> QueryPlan:
    """产出查询计划。``chat`` 为 None 时退化为 direct（离线评测/无 key 时也能跑）。

    ``extra_weight`` 是新增 query（假答案 / 子问题 / 上位问题）的权重。**默认 0.4 而不是 0.8**：
    实测 0.8 时 R@3/@5 涨了但 R@1 掉 4~7pp——LLM 改写出来的问句更"宽"，把原本排第一的精确命中
    挤了下去。0.3~0.4 是"补召回但不抢头部"的折中。
    """
    strategy = (strategy or "direct").lower()
    if strategy == "auto":
        strategy = "backtrack" if needs_expansion(question) else "direct"
    if strategy == "direct" or chat is None:
        return QueryPlan("direct", [(question, 1.0)])

    try:
        if strategy == "hyde":
            passage = _chat_text(chat, HYDE_PROMPT, question)
            passage = re.sub(r"\s+", " ", passage)[:300]
            if len(passage) < 20:
                return QueryPlan("direct", [(question, 1.0)], note="hyde 生成太短，退回 direct")
            # 原始问题权重更高：HyDE 只负责"换个说法"，不能反客为主
            return QueryPlan("hyde", [(question, 1.0), (passage, extra_weight)])

        if strategy == "subquery":
            text = _chat_text(chat, SUBQUERY_PROMPT, question, max_tokens=200)
            subs = [line for line in _lines(text) if line != question][:max_sub]
            if not subs:
                return QueryPlan("direct", [(question, 1.0)], note="子问题解析为空，退回 direct")
            queries = [(question, 1.0)] + [(sub, extra_weight) for sub in subs]
            return QueryPlan("subquery", queries)

        if strategy == "backtrack":
            text = _chat_text(chat, BACKTRACK_PROMPT, question, max_tokens=80)
            broad = _lines(text)[0] if _lines(text) else ""
            if len(broad) < 4 or broad == question:
                return QueryPlan("direct", [(question, 1.0)], note="回溯问题无效，退回 direct")
            return QueryPlan("backtrack", [(question, 1.0), (broad, extra_weight)])
    except Exception as exc:  # noqa: BLE001 - 生成失败不能拖垮检索
        return QueryPlan(strategy, [(question, 1.0)], note=f"{strategy} 失败，退回 direct：{exc}")

    return QueryPlan("direct", [(question, 1.0)], note=f"未知策略 {strategy}")


def fuse_hits(hit_lists: list[list[dict]], weights: list[float], top: int, k: int = 60) -> list[dict]:
    """多路命中的 RRF 融合（``retrieve.hybrid.fuse`` 的轻包装，只按 chunk_id 去重）。"""
    from retrieve import hybrid

    if not hit_lists:
        return []
    if len(hit_lists) == 1:
        return hit_lists[0][:top]
    return hybrid.fuse(hit_lists, weights=weights, k=k, top=top, dedupe=None)


__all__ = ["STRATEGIES", "QueryPlan", "plan", "fuse_hits", "needs_expansion"]
