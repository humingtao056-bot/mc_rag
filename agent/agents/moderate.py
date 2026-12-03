"""审核子 Agent：发帖后先过机器审核，再交人工确认。

为什么要两层：机器擅长"快速、一致、不知疲倦"地做规则判断（广告、联系方式、明显跑题），
人擅长"语境和边界"。所以这里的判断只有三种：

- `reject`：明确违规或明确与 Minecraft 无关 —— 直接退回，作者能看到理由；
- `pending_admin`：机器认为可以，但**仍然要管理员点确认**才发布（不自动上线）；
- `reject` 之外没有"发布"这个动作，Agent 永远不自己发帖。

三条轨（和参考项目试卷批改的"三轨并行"同一个思路）：

1. **规则轨**（正则，零成本）：广告/联系方式/外挂下载/引流短链，命中高危直接退回；
2. **主题轨**（LLM）：这篇帖子是否与 Minecraft 相关（含模组、光影、红石、服务器、建筑、命令）；
3. **合规轨**（LLM）：违规类型与严重度（广告、诈骗、涉政、色情、暴力、人身攻击、隐私、外挂破解）。

汇总时规则轨的高危 > 合规轨的高危 > 主题轨低分，任何一条"硬"理由都能退回；都没问题就
进 `pending_admin` 让人过一眼。
"""

from __future__ import annotations

import json
import logging
import re
import time

from ..runtime import END, Graph

logger = logging.getLogger("MC_RAG")

# ---------------------------------------------------------------- 规则轨
RULES: list[tuple[str, re.Pattern[str], str, str]] = [
    ("contact", re.compile(r"(加|联系)\s*(我|微信|VX|vx|QQ|qq)\s*[:：]?\s*[\w\-]{5,}"), "high", "疑似引流联系方式"),
    ("qq_number", re.compile(r"(?<!\d)[1-9]\d{5,10}(?!\d)\s*(?:QQ|qq|扣扣)?"), "low", "出现疑似 QQ 号"),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "high", "出现手机号"),
    ("url_short", re.compile(r"https?://(?:t\.cn|url\.cn|dwz\.cn|bit\.ly|tinyurl\.com)/\S+"), "medium", "短链"),
    ("cheat", re.compile(r"(外挂|作弊|透视|飞行挂|自动钓鱼挂|bhop|killaura|xtreme)", re.I), "high", "外挂/作弊内容"),
    ("crack", re.compile(r"(破解版|盗版下载|免费领取|激活码出售|充值优惠)"), "medium", "破解/交易引流"),
    ("ad", re.compile(r"(代练|接单|出售账号|收购|招人刷|私服广告|开服一条龙)"), "high", "商业广告"),
    ("gamble", re.compile(r"(赌博|博彩|下注|菠菜)"), "high", "赌博相关"),
]

# 明显的非 MC 领域关键词：只作为"主题轨"的辅助证据，不单独退回
OFFTOPIC_HINTS = re.compile(
    r"(考研|四六级|雅思|公务员|Java\s*面试|Python\s*爬虫|股票|基金|减肥|医美|签证|租房|招聘\s*前端)"
)

TOPIC_PROMPT = """你是 Minecraft 中文论坛的准入审核。判断下面这篇帖子是否与 Minecraft 游戏相关。
相关范围包括：原版玩法（方块/生物/红石/附魔/酿造/建筑/命令）、模组与整合包、光影与资源包、
服务器与联机、数据包与资源包制作、游戏报错与排障、以及 Minecraft 社区文化。
【不算相关】：其他游戏、编程/IT 技术无关话题、学习考试、生活闲聊、商业推广。

只输出 JSON：
{"on_topic": true/false, "score": 0.0-1.0, "reason": "不超过 40 字"}
score 表示**相关程度**：0 = 完全无关，1 = 高度相关（不要输出"置信度"）。"""

SAFETY_PROMPT = """你是 Minecraft 中文论坛的内容安全审核。检查帖子是否包含违规内容。
违规类型：广告引流、诈骗、赌博、色情、暴力血腥、人身攻击、隐私泄露（手机号/真实姓名/住址）、
外挂与破解传播、政治敏感、违法交易。

只输出 JSON：
{"violations": [{"type": "...", "severity": "high|medium|low", "quote": "原文片段不超过 30 字"}],
 "risk": 0.0-1.0, "reason": "不超过 40 字"}
没有违规就返回空数组和 risk<=0.1。"""


class ModerateAgent:
    """审核子 Agent。`review()` 返回可直接存库并展示给作者的结论。"""

    def __init__(self, chat_client=None, vision=None) -> None:
        self.chat = chat_client
        self.vision = vision
        builder = Graph("moderate", max_steps=8)
        builder.add_node("rules", self._rules)
        builder.add_node("describe_media", self._describe_media)
        builder.add_node("topic", self._topic)
        builder.add_node("safety", self._safety)
        builder.add_node("decide", self._decide)
        builder.set_entry("rules")
        builder.add_edge("rules", "describe_media")
        builder.add_edge("describe_media", "topic")
        builder.add_edge("topic", "safety")
        builder.add_edge("safety", "decide")
        builder.add_edge("decide", END)
        self.graph = builder

    # ------------------------------------------------------------ 入口
    def review(self, post: dict, media: list[dict] | None = None) -> dict:
        started = time.perf_counter()
        state = {
            "post": post,
            "media": media or [],
            "rule_hits": [],
            "captions": [],
            "topic": None,
            "safety": None,
            "decision": "pending_admin",
            "reason": "",
            "checks": [],
        }
        state = self.graph.run(state)
        verdict = {
            "decision": state["decision"],
            "reason": state["reason"],
            "rule_hits": state["rule_hits"],
            "on_topic": bool((state["topic"] or {}).get("on_topic")),
            "topic_score": float((state["topic"] or {}).get("score") or 0.0),
            "topic_reason": (state["topic"] or {}).get("reason", ""),
            "violations": (state["safety"] or {}).get("violations") or [],
            "risk": float((state["safety"] or {}).get("risk") or 0.0),
            "safety_reason": (state["safety"] or {}).get("reason", ""),
            "captions": state["captions"],
            "needs_image_review": bool(state.get("needs_image_review")),
            "checks": state["checks"],
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
            "model": "moderator",
        }
        logger.info(
            "审核完成：post=%s decision=%s risk=%.2f on_topic=%s %dms",
            post.get("id"), verdict["decision"], verdict["risk"], verdict["on_topic"], verdict["elapsed_ms"],
        )
        return verdict

    # ------------------------------------------------------------ 节点
    def _rules(self, state: dict) -> dict:
        text = self._plain_text(state)
        hits = []
        for name, pattern, severity, note in RULES:
            for match in pattern.finditer(text):
                hits.append({"type": name, "severity": severity, "note": note, "quote": match.group(0)[:30]})
                break
        state["rule_hits"] = hits
        state["checks"].append({"track": "rule", "hits": len(hits)})
        return {"rule_hits": hits}

    def _describe_media(self, state: dict) -> dict:
        captions: list[dict] = []
        for item in state["media"]:
            if item.get("kind") != "image":
                continue
            if self.vision is None:
                captions.append({"media_id": item.get("id"), "caption": "", "error": "未启用图片理解"})
                continue
            try:
                info = self.vision(item.get("path") or "")
                captions.append({"media_id": item.get("id"), "filename": item.get("filename"), **info})
            except Exception as exc:  # noqa: BLE001 - 理解失败不该挡住发帖
                logger.warning("图片理解失败：%s", exc)
                captions.append({"media_id": item.get("id"), "caption": "", "error": str(exc)[:100]})
        state["captions"] = captions
        state["checks"].append({"track": "vision", "images": len(captions)})
        return {"captions": captions}

    def _topic(self, state: dict) -> dict:
        prompt = self._user_prompt(state)
        data = self._ask(TOPIC_PROMPT, prompt)
        topic = {
            "on_topic": bool(data.get("on_topic")) if data else self._rule_topic_fallback(state),
            "score": float(data.get("score") or 0.0) if data else 0.5,
            "reason": str(data.get("reason") or ("模型不可用，按关键词判断" if not data else ""))[:120],
        }
        state["topic"] = topic
        state["checks"].append({"track": "topic", "on_topic": topic["on_topic"], "score": topic["score"]})
        return {"topic": topic}

    def _safety(self, state: dict) -> dict:
        prompt = self._user_prompt(state)
        data = self._ask(SAFETY_PROMPT, prompt)
        safety = {
            "violations": (data or {}).get("violations") or [],
            "risk": float((data or {}).get("risk") or 0.0),
            "reason": str((data or {}).get("reason") or "")[:120],
        }
        # 规则轨已经确定的高危项，就算模型漏判也要并进来
        for hit in state["rule_hits"]:
            if hit["severity"] == "high":
                safety["violations"].append(
                    {"type": hit["type"], "severity": "high", "quote": hit["quote"], "source": "rule"}
                )
                safety["risk"] = max(safety["risk"], 0.9)
        state["safety"] = safety
        state["checks"].append({"track": "safety", "violations": len(safety["violations"]), "risk": safety["risk"]})
        return {"safety": safety}

    def _decide(self, state: dict) -> dict:
        topic = state["topic"] or {}
        safety = state["safety"] or {}
        high = [v for v in safety["violations"] if v.get("severity") == "high"]
        medium = [v for v in safety["violations"] if v.get("severity") == "medium"]

        if high:
            types = "、".join(sorted({str(v.get("type")) for v in high}))
            decision = "reject"
            reason = f"命中高危违规：{types}"
        elif not topic.get("on_topic") or topic.get("score", 1.0) < 0.4:
            decision = "reject"
            reason = f"判定与 Minecraft 无关（{topic.get('reason') or '主题不相关'}）"
        elif safety.get("risk", 0) >= 0.75 or len(medium) >= 2:
            decision = "reject"
            reason = f"风险偏高（risk={safety.get('risk', 0):.2f}，{len(medium)} 条中危）"
        else:
            decision = "pending_admin"
            bits = ["机器审核通过"]
            if medium:
                bits.append(f"{len(medium)} 条中危待人工确认")
            if topic.get("score", 0) < 0.6:
                bits.append("主题相关性一般")
            reason = "；".join(bits)

        # 图片理解不可用时，图片内容只能靠人工看：打个标记，管理员界面会高亮
        images = [c for c in (state.get("captions") or []) if c.get("error")]
        needs_image_review = bool(images) and decision == "pending_admin"
        if needs_image_review:
            reason = f"{reason}；{len(images)} 张图片需管理员人工查看内容"

        state["decision"] = decision
        state["reason"] = reason
        state["needs_image_review"] = needs_image_review
        state["checks"].append(
            {"track": "decide", "decision": decision, "needs_image_review": needs_image_review}
        )
        return {"decision": decision, "reason": reason, "needs_image_review": needs_image_review}

    # ------------------------------------------------------------ 工具
    def _plain_text(self, state: dict) -> str:
        post = state["post"]
        parts = [str(post.get("title") or ""), str(post.get("body") or "")]
        for item in state["media"]:
            text = item.get("extract_text") or ""
            if text:
                parts.append(text[:4000])
        for caption in state.get("captions") or []:
            if caption.get("caption"):
                parts.append(caption["caption"])
        return "\n".join(parts)

    def _user_prompt(self, state: dict) -> str:
        post = state["post"]
        media = state["media"]
        lines = [
            f"标题：{post.get('title')}",
            f"分类：{post.get('category')}",
            f"正文：\n{str(post.get('body') or '')[:3000]}",
        ]
        docs = [m for m in media if m.get("kind") == "document" and m.get("extract_text")]
        for item in docs[:2]:
            lines.append(f"附件《{item.get('filename')}》节选：\n{item['extract_text'][:1500]}")
        caps = [c for c in state.get("captions") or [] if c.get("caption")]
        if caps:
            lines.append("图片描述：" + "；".join(c["caption"] for c in caps[:3]))
        images = [m for m in media if m.get("kind") == "image"]
        if images:
            lines.append(f"（含 {len(images)} 张图片）")
        return "\n\n".join(lines)

    def _rule_topic_fallback(self, state: dict) -> bool:
        """模型不可用时的兜底：标题正文里出现明显的非 MC 领域词就算跑题。"""
        text = self._plain_text(state)
        return not bool(OFFTOPIC_HINTS.search(text))

    def _ask(self, system: str, user: str) -> dict | None:
        if self.chat is None:
            return None
        try:
            from ..llm import chat_json  # 局部导入，避免无 key 时导入即失败

            return chat_json(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                client=self.chat,
                max_tokens=400,
            )
        except Exception as exc:  # noqa: BLE001 - 审核要能降级
            logger.warning("审核模型调用失败：%s", exc)
            return None
