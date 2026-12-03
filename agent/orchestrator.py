"""编排器：判断一句话该交给哪个 Agent，或者串哪几个 Agent。

设计原则和参考项目不同：**能确定性判断的就不问模型**。
- 粘了崩溃日志 → 直接 setup（日志特征太明显，让模型判断纯属浪费 token）
- 其余先用规则看长度/问句形态，拿不准才让模型在 qa / setup / pipeline 里选。

pipeline 目前一条：`troubleshoot` = setup（定位主因）→ qa（按主因补知识/替代方案）。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from .llm import chat_json

logger = logging.getLogger("MC_RAG.agent.orchestrator")

# 崩溃日志的确定性特征：命中任意两条就当排障请求
CRASH_MARKERS = [
    re.compile(r"-{4,}\s*Minecraft Crash Report\s*-{4,}", re.I),
    re.compile(r"^Caused by:\s", re.M),
    re.compile(r"^\s+at [\w.$]+\([\w.]+\.java:\d+\)", re.M),
    re.compile(r"\b(java\.lang\.\w+(Error|Exception)|net\.neoforged|net\.minecraftforge|net\.fabricmc)\b"),
    re.compile(r"(Exit code|crash-report|latest\.log)", re.I),
]

ROUTE_PROMPT = """你是 Minecraft 助手的前台路由。根据用户这句话，判断该由哪个 Agent 处理。

可选：
- qa：玩法/机制/模组用法/光影配置这类"知识问题"（默认选这个）
- setup：用户明显在报错、崩溃、启动失败（但没贴完整日志）
- pipeline：需要先排障再补知识（例如"崩了，顺便告诉我怎么装这个模组"）
- create：让助手"做东西"——数据包、命令、红石电路（例如"做个每 5 秒发苹果的数据包"）

只输出 JSON：{"agent": "qa|setup|pipeline|create", "confidence": 0-1, "reason": "一句话"}
不要输出解释性文字。"""

# "让我做点什么"的说法：数据包 / 命令 / 红石时序。宁可漏判（落到问答）也不要错判，
# 因为创作会真的生成文件。
CREATE_PATTERNS = [
    re.compile(r"(?:帮我|给我|请)?(?:做|写|生成|搭|画|弄)(?:一|个|条|份|下)[^。！？]{0,24}(?:数据包|datapack|命令|指令|函数|mcfunction)", re.I),
    re.compile(r"(?:数据包|datapack)\s*(?:要|实现|用来|做)", re.I),
    re.compile(r"(?:每|每隔)\s*\d+(?:\.\d+)?\s*(?:秒|s|刻|tick)[^。！？]{0,20}(?:给|发|执行|播放|清除|传)", re.I),
    re.compile(r"(?:做|搭|设计|生成)[^。！？]{0,10}红石[^。！？]{0,12}(?:延迟|电路|时序)", re.I),
]

# 明显在"问"而不是"让做"：出现这些就不按创作处理（除非同时有明确的"做 X"动词）
QA_HINTS = re.compile(r"(怎么|如何|为什么|是什么|啥是|区别|多少|原理|教程|可以吗|能不能|吗[？?]?$)")
CREATE_VERBS = re.compile(r"(帮我|给我|请)?(?:做|写|生成|搭|画|弄)(?:一|个|条|份|下)")


@dataclass
class RouteDecision:
    agent: str = "qa"
    confidence: float = 0.0
    reason: str = ""
    source: str = "rule"  # rule / llm / fallback
    steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
            "source": self.source,
            "steps": self.steps,
        }


def looks_like_crash(text: str) -> bool:
    """两条以上特征才认，避免把"游戏崩溃了怎么办"这种一句话也判成日志。"""
    hits = sum(1 for pattern in CRASH_MARKERS if pattern.search(text))
    return hits >= 2


def looks_like_create(text: str) -> bool:
    """判断是不是"让我做东西"。命中一条即可——这类请求误判成问答只是白问一句，
    误判成创作却会真的生成文件，所以规则写得偏保守（要求出现动作+产物）。"""
    return any(pattern.search(text) for pattern in CREATE_PATTERNS)


def looks_like_smalltalk(text: str) -> bool:
    """招呼/感谢/道别/自我介绍：规则命中就套模板，不查库也不调模型。"""
    from . import smalltalk

    return smalltalk.reply(text) is not None


class Orchestrator:
    def __init__(self, qa_agent, setup_agent, llm_client=None, create_agent=None):
        self.qa = qa_agent
        self.setup = setup_agent
        self.create_agent = create_agent
        self._llm = llm_client

    # ------------------------------------------------------------ 路由
    def route(self, text: str) -> RouteDecision:
        text = (text or "").strip()
        if not text:
            return RouteDecision("qa", 0.0, "空输入", "fallback")

        if looks_like_smalltalk(text):
            return RouteDecision("smalltalk", 1.0, "招呼语/感谢语：模板直答", "rule")

        if looks_like_crash(text):
            return RouteDecision("pipeline", 0.95, "命中崩溃日志特征（≥2 条）：排障 → 补知识", "rule")

        # "帮我做个数据包/命令/红石电路"：这类请求有明确产物，先按规则认出来
        if self.create_agent is not None and looks_like_create(text):
            return RouteDecision("create", 0.88, "命中创作特征（要数据包/命令/红石电路）", "rule")

        # 明确在说"报错/崩溃/启动不了"但没贴日志：先排障更合适
        if re.search(r"(崩溃|闪退|启动不了|启动失败|报错|进不去游戏|卡在加载)", text) and len(text) < 200:
            return RouteDecision("pipeline", 0.72, "描述里有故障词，先排障再补知识", "rule")

        try:
            decision = chat_json(
                [
                    {"role": "system", "content": ROUTE_PROMPT},
                    {"role": "user", "content": text[:500]},
                ],
                client=self._llm,
                max_tokens=120,
            )
            agent = str(decision.get("agent") or "qa").lower()
            if agent not in {"qa", "setup", "pipeline", "create"}:
                agent = "qa"
            if agent == "create" and self.create_agent is None:
                agent = "qa"
            return RouteDecision(
                agent,
                float(decision.get("confidence") or 0.5),
                str(decision.get("reason") or "")[:120],
                "llm",
            )
        except Exception as exc:  # 路由失败不能挡住回答
            logger.warning("路由模型不可用，回退 qa：%s", exc)
            return RouteDecision("qa", 0.3, "路由失败，按知识问答处理", "fallback")

    # ------------------------------------------------------------ 执行
    def run(self, text: str, session_id: str = "default", **kwargs) -> dict:
        started = time.perf_counter()

        # 招呼语/感谢语走模板：不检索、不调模型，几毫秒返回。
        # 放在最前面，是因为"你好""谢谢"在意图分类里是闲聊分支，仍要花一次模型调用。
        from . import smalltalk

        chat = smalltalk.reply(text)
        if chat:
            decision = RouteDecision("smalltalk", 1.0, f"招呼语模板直答（{chat['category']}）", "rule")
            result = {
                "gate": "smalltalk",
                "answer": chat["text"],
                "sources": [],
                "confidence": 1.0,
                "level": "high",
                "trace": [{"node": "smalltalk", "ms": 0.0}],
            }
            return self._wrap(result, decision, [], started)

        decision = self.route(text)
        steps: list[dict] = []

        if decision.agent == "qa":
            result = self._ensure_answer(self.qa.run(text, session_id=session_id, **kwargs))
            return self._wrap(result, decision, steps, started)

        if decision.agent == "create" and self.create_agent is not None:
            result = self.create_agent.run(text, session_id=session_id)
            artifact = dict(result.get("artifact") or {})
            if artifact.get("filename"):
                artifact["url"] = f"/api/artifact/{artifact['filename']}"
            result["artifact"] = artifact or None
            steps.append(
                {
                    "agent": "create",
                    "kind": result.get("kind"),
                    "artifact": artifact.get("filename"),
                    "problems": len(result.get("problems") or []),
                }
            )
            return self._wrap(result, decision, steps, started)

        if decision.agent == "setup":            # 只有粘贴了日志才真能排障；否则让 QA 先问清楚
            if not looks_like_crash(text):
                result = self._ensure_answer(self.qa.run(text, session_id=session_id, **kwargs))
                result["note"] = "看起来是故障描述，但没贴日志；已按知识问答处理。粘贴 crash-report 可走排障。"
                return self._wrap(result, decision, steps, started)
            result = self.setup.diagnose(text, session_id=session_id)
            steps.append({"agent": "setup", "answer": result.get("answer", ""), "elapsed_ms": None})
            return self._wrap(result, decision, steps, started)

        # pipeline：setup → qa
        if looks_like_crash(text):
            setup_result = self.setup.diagnose(text, session_id=session_id)
            steps.append(
                {
                    "agent": "setup",
                    "answer": setup_result.get("answer", ""),
                    "confidence": setup_result.get("confidence", 0.0),
                }
            )
            follow = self._followup_question(setup_result)
            qa_result = self._ensure_answer(self.qa.run(follow, session_id=session_id, **kwargs))
            steps.append({"agent": "qa", "question": follow, "answer": qa_result.get("answer") or ""})
            merged = dict(setup_result)
            merged["gate"] = "pipeline"
            merged["followup"] = {"question": follow, "answer": qa_result.get("answer"), "sources": qa_result.get("sources")}
            merged["answer"] = (setup_result.get("answer") or "") + "\n\n---\n\n**补充说明**（知识库）\n" + (
                qa_result.get("answer") or ""
            )
            return self._wrap(merged, decision, steps, started, extra_trace=qa_result.get("trace"))

        # 只说了"崩了"但没贴日志：给排查清单 + 要日志，别硬猜
        result = self._ensure_answer(self.qa.run(text, session_id=session_id, **kwargs))
        if result.get("gate") in {"chitchat", "low"}:
            result["gate"] = "pipeline"
            result["answer"] = (
                "想帮你定位就得看到日志。请把 `crash-report.txt`（或 `logs/latest.log`）里 "
                "`---- Minecraft Crash Report ----` 之后的内容整段粘进来，"
                "我会解析版本/加载器/模组清单，再逐项核对兼容性。\n\n"
                "临时可以先自查三件事：\n"
                "1. **是不是刚加了模组**——把最近加入的 jar 移出 mods 目录再启动；\n"
                "2. **前置是否齐全**——模组页写的 dependencies 有没有一起装；\n"
                "3. **版本是否对**——游戏版本、加载器版本、模组版本三者要同一分支。"
            )
        return self._wrap(result, decision, steps, started)

    def _ensure_answer(self, result: dict) -> dict:
        """QA 图只负责拼提示词，这里把 messages 真正发给模型。"""
        if result.get("answer") is None and result.get("messages"):
            from .llm import chat_text

            try:
                out = chat_text(result["messages"], client=self._llm)
                result["answer"] = out.get("text", "")
                result["usage"] = out.get("usage") or {}
            except Exception as exc:
                logger.warning("生成失败：%s", exc)
                result["answer"] = "（生成失败，请稍后重试）"
        return result

    @staticmethod
    def _followup_question(setup_result: dict) -> str:
        """排障结论里通常带模组名，据此补一条知识问题。"""
        diagnosis = setup_result.get("diagnosis") or {}
        suspects = diagnosis.get("suspects") or []
        mod = suspects[0].get("mod") if suspects else ""
        if mod:
            return f"{mod} 这个模组在 Minecraft 里是做什么的？应该怎么正确安装和搭配版本？"
        return "Minecraft 模组版本不匹配导致启动失败时，一般的排查顺序是什么？"

    @staticmethod
    def _wrap(result: dict, decision: RouteDecision, steps: list[dict], started: float, extra_trace=None) -> dict:
        payload = dict(result)
        payload["orchestrator"] = decision.to_dict()
        payload["pipeline_steps"] = steps
        payload["total_ms"] = round((time.perf_counter() - started) * 1000, 1)
        if extra_trace:
            payload.setdefault("trace", []).extend(extra_trace)
        return payload

    # ------------------------------------------------------------ 调试
    def explain(self, text: str) -> dict:
        decision = self.route(text)
        return {"decision": decision.to_dict(), "crash_like": looks_like_crash(text)}
