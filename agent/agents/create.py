"""创作 Agent：把"我要一个 X"变成能直接用的东西。

三条能力，判定方式不同：
- 红石时序：**纯算术**，不让模型算（`artifacts.plan_delay`）。
- 命令：模型生成后逐行静态校验（语法白名单 + 括号配平），不合格让模型改一次。
- 数据包：生成函数文件 → 校验 → 打成 zip（`artifacts.build_datapack`），给下载链接。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

from agent import config, llm, tools
from agent.artifacts import (
    build_datapack,
    plan_delay,
    validate_functions,
    validate_objectives,
)
from agent.runtime import END, Graph

SYSTEM_CREATE = """你是 Minecraft 资深玩家与技术作者，负责把需求落成可以直接用的东西。

只依据资料和常识生成；不确定的语法宁可少写，并在"notes"里说明。
输出**只**一个 JSON 对象，不要多余文字：
{
  "kind": "datapack" | "command" | "redstone",
  "name": "英文文件名，短横线分隔",
  "namespace": "小写英文命名空间，如 apple_timer",
  "summary": "一句话说明这东西做什么",
  "functions": {"tick": ["give @p apple"], "load": ["say loaded"]},
  "commands": ["/give @p diamond 1"],
  "install_steps": ["把 zip 放进 world/datapacks/", "/reload"],
  "redstone_steps": ["3 个中继器调到 4 档（8 刻）"],
  "notes": ["1.21 之后 pack_format 是 48"]
}

约定：
- functions 的键是函数名，值是该函数里的命令列表（**不要写 / 前缀**，mcfunction 里不需要）。
- tick / load 会自动登记到 minecraft/tags/function 下，tag 文件由系统生成，**不要**在 notes 里提醒"未包含 tag 文件 / 需自行补"这类内容。
- 命令必须完整可执行，坐标写相对 ~ ~ ~ 或用执行上下文，别写 <x> 占位符。
"""

USER_CREATE = """玩家需求：{question}

可参考的知识库片段（可能为空）：
{context}

请按上面的 JSON 格式输出。"""


@dataclass
class CreateResult:
    kind: str = ""
    answer: str = ""
    artifact: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)
    generator: dict = field(default_factory=dict)
    retrieved: int = 0
    elapsed_ms: int = 0
    trace: list = field(default_factory=list)


VERSION_RE = re.compile(r"\b(1\.(?:1[6-9]|2\d)(?:\.\d{1,2})?)\b")

# 本 Agent 造不出来的东西：明确说清楚，别硬编一个装上去不生效的包
UNSUPPORTED_HINTS = [
    (("资源包", "材质包", "resource pack", "贴图"), "资源包（贴图/材质）不是数据包，需要改 assets 目录与模型文件"),
    (("模组", "mod ", "forge", "fabric mod", "neoforge"), "自定义模组需要 Java 代码与构建环境，这里只能生成数据包/命令"),
    (("插件", "bukkit", "spigot", "paper"), "服务端插件是 Java 程序，不能靠数据包实现"),
    (("自定义模型", "custom model", "3d 模型", "模型文件", "blockbench"), "自定义模型属于资源包，需要 .json 模型 + 贴图"),
    (("kubejs", "crafttweaker"), "脚本模组（KubeJS/CraftTweaker）要写 JS/ZenScript，不属于原版数据包"),
    (("界面", "gui", "hud"), "原版数据包改不了客户端界面，需要客户端模组"),
    (
        ("战利品表", "掉落表", "loot table"),
        "战利品表是 data/<ns>/loot_table/*.json，当前只生成 mcfunction，暂时不产出 JSON 数据文件",
    ),
    (
        ("进度", "成就", "advancement"),
        "进度是 data/<ns>/advancement/*.json，当前只生成 mcfunction，暂时不产出 JSON 数据文件",
    ),
    (
        ("配方", "合成表", "recipe"),
        "配方是 data/<ns>/recipe/*.json，当前只生成 mcfunction，暂时不产出 JSON 数据文件",
    ),
    ("谓词", "谓词是 data/<ns>/predicate/*.json，当前只生成 mcfunction，暂时不产出 JSON 数据文件"),
    (
        ("结构", "structure", "维度", "dimension", "自定义生物群系", "custom biome"),
        "结构/维度/生物群系属于世界生成 JSON，当前 Agent 不覆盖",
    ),
]


def detect_version(text: str) -> str:
    """从需求里抠游戏版本（1.21.1 / 1.20.4 …），抠不到留空交给调用方兜底。"""
    match = VERSION_RE.search(text or "")
    return match.group(1) if match else ""


LOOT_PATTERN = re.compile(r"(僵尸|骷髅|苦力怕|爬行者|怪物|生物|猪|牛|羊).{0,12}(掉落|掉).{0,8}(钻石|铁|金|物品|装备|经验)")


def unsupported_reason(text: str) -> str:
    lowered = (text or "").lower()
    for words, reason in UNSUPPORTED_HINTS:
        if any(word in lowered or word in (text or "") for word in words):
            return reason
    if LOOT_PATTERN.search(text or "") and "清除" not in (text or ""):
        return "改生物掉落属于战利品表（JSON），当前只生成 mcfunction，暂时不产出 JSON 数据文件"
    return ""


def _guess_kind(text: str) -> str:
    """确定性判断优先，判断不了才交给模型。"""
    lowered = text.lower()
    if any(word in text for word in ("数据包", "datapack", "函数文件", "mcfunction")):
        return "datapack"
    if any(word in text for word in ("红石", "中继器", "延迟", "游戏刻", "计时", "脉冲")):
        if any(word in text for word in ("刻", "秒", "tick")):
            return "redstone"
    if text.strip().startswith("/") or "命令" in text or "command" in lowered:
        return "command"
    if any(word in text for word in ("红石", "中继器")):
        return "redstone"
    return ""


def _parse_ticks(text: str) -> int:
    """从"5 秒""30 刻""14 游戏刻""7 红石刻""1.5s"里抠出目标刻数。"""
    import re

    match = re.search(r"(\d+)\s*红石刻", text)
    if match:
        return int(match.group(1)) * 2
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s\b|second)", text, re.I)
    if match:
        return int(round(float(match.group(1)) * 20))
    match = re.search(r"(\d+)\s*(?:游戏)?(?:刻|tick|t\b)", text, re.I)
    if match:
        return int(match.group(1))
    return 0


class CreateAgent:
    def __init__(self, chat_client=None, kb_search=None):
        self._llm = chat_client
        self._kb = kb_search or tools.search_kb

    # ------------------------------------------------------------------
    def _client(self):
        if self._llm is None:
            self._llm = llm.make_client(config.LLM_PROVIDER, config.LLM_MODEL, 0.3)
        return self._llm

    def _retrieve(self, state: dict) -> dict:
        question = state["question"]
        state["retrieved"] = 0
        state["context"] = ""
        try:
            result = self._kb(question, top_k=4)
            hits = result.get("hits", []) if isinstance(result, dict) else result
            state["retrieved"] = len(hits)
            blocks = []
            for index, hit in enumerate(hits[:4], 1):
                title = hit.get("title", "")
                heading = hit.get("heading_text", "")
                text = (hit.get("text") or "")[:600]
                blocks.append(f"[{index}] {title} › {heading}\n{text}")
            state["context"] = "\n\n".join(blocks)
        except Exception:  # 检索失败不该挡住创作
            state["context"] = ""
        return {}

    # ------------------------------------------------------------------
    def _generate(self, state: dict) -> dict:
        question = state["question"]
        prompt = USER_CREATE.format(question=question, context=state.get("context") or "（无）")
        payload = {}
        try:
            payload = llm.chat_json(
                [{"role": "system", "content": SYSTEM_CREATE}, {"role": "user", "content": prompt}],
                client=self._client(),
                max_tokens=1400,
            )
        except Exception as exc:  # 模型返回不是 JSON 时兜底
            state["error"] = f"生成失败：{exc}"
            payload = {}
        state["draft"] = payload if isinstance(payload, dict) else {}
        return {}

    def _validate(self, state: dict) -> dict:
        draft = state.get("draft") or {}
        functions = draft.get("functions") or {}
        commands = [line for line in (draft.get("commands") or []) if isinstance(line, str)]
        problems = validate_functions(
            {k: [str(x) for x in v] for k, v in functions.items() if isinstance(v, list)},
            namespace=str(draft.get("namespace") or ""),
        )
        cleaned = {k: [str(x) for x in v] for k, v in functions.items() if isinstance(v, list)}
        problems.extend(validate_objectives(cleaned))
        for index, line in enumerate(commands, 1):
            from agent.artifacts import validate_command

            ok, message = validate_command(line)
            if not ok:
                problems.append({"function": "(commands)", "line": index, "code": line, "error": message})
        state["problems"] = problems
        state["attempts"] = int(state.get("attempts", 0)) + 1
        if problems:
            state["draft"]["notes"] = list(draft.get("notes") or []) + [
                f"{len(problems)} 条命令未通过静态校验，见问题清单"
            ]
        return {}

    def _repair(self, state: dict) -> dict:
        """带错误信息让模型改一次——这是 Agent 与一次性生成的差别。"""
        if not state.get("problems"):
            return {}
        lines = [f"第 {p['line']} 行：{p['code']} → {p['error']}" for p in state["problems"][:10]]
        prompt = (
            "你上一次的输出有几行没通过校验，请只修正这些问题并重新输出完整 JSON（格式同前）：\n"
            + "\n".join(lines)
            + "\n\n原始需求：" + state["question"]
        )
        try:
            payload = llm.chat_json(
                [
                    {"role": "system", "content": SYSTEM_CREATE},
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": json.dumps(state.get("draft"), ensure_ascii=False)[:3000]},
                ],
                client=self._client(),
                max_tokens=1400,
            )
            if isinstance(payload, dict) and payload:
                state["draft"] = payload
                state["repaired"] = True
        except Exception:
            pass
        return {}

    def _package(self, state: dict) -> dict:
        draft = state.get("draft") or {}
        kind = state.get("kind") or draft.get("kind") or "datapack"
        question = state["question"]

        if kind == "redstone" or (not draft and state.get("ticks")):
            ticks = state.get("ticks") or 0
            plan = plan_delay(ticks)
            state["plan"] = plan.to_dict()
            steps = [f"{len(plan.repeaters)} 个中继器依次调到 " + "、".join(f"{d // 2} 档" for d in plan.repeaters)] if plan.repeaters else []
            if plan.remainder:
                steps.append(f"余下 {plan.remainder} 刻用红石火把/比较器补")
            if ticks % 2:
                steps.append("目标是奇数刻，单靠中继器做不到，需要火把或半砖")
            state["answer_steps"] = steps
            return {}

        functions = draft.get("functions") or {}
        if kind == "datapack" and functions and not state.get("unsupported"):
            cleaned = {str(k): [str(line) for line in (v or [])] for k, v in functions.items() if isinstance(v, list)}
            artifact = build_datapack(
                draft.get("name") or "mcrag_pack",
                draft.get("namespace") or "mcrag",
                cleaned,
                str(state.get("version") or draft.get("version") or "1.21"),
            )
            state["artifact"] = artifact
        return {}

    def _compose(self, state: dict) -> dict:
        draft = state.get("draft") or {}
        kind = state.get("kind") or draft.get("kind") or ("redstone" if state.get("plan") else "command")
        lines: list[str] = []
        summary = draft.get("summary") or ""
        if state.get("unsupported"):
            lines.append(
                "**这件事数据包做不到**：" + str(state["unsupported"]) + "。"
                "下面给的是能落地的替代方案（数据包 / 命令 / 红石），不会硬塞一个装上去不生效的包。"
            )
        if summary:
            lines.append(summary)
        if state.get("plan"):
            plan = state["plan"]
            lines.append(f"**目标延迟**：{plan['target_ticks']} 刻（{plan['seconds']} 秒）")
            # 档位拆分是纯算术，放最前面当"标准答案"；模型给的搭法降级成补充
            lines.append("**推荐搭法（确定性计算）**：")
            split = " + ".join(str(t) for t in plan["repeaters"]) or "0"
            lines.append(
                f"- {len(plan['repeaters'])} 个中继器，档位按 {split} 刻依次串接（每个 2–8 刻）"
            )
            if plan.get("remainder_ticks"):
                lines.append(f"- 还差 {plan['remainder_ticks']} 刻，用红石火把/比较器补")
            lines.append(f"- {plan['note']}")
        if draft.get("redstone_steps"):
            lines.append("**模型给的搭法（可对照着看）**：")
            for step in draft["redstone_steps"]:
                lines.append(f"- {step}")
        commands = draft.get("commands") or []
        if commands:
            lines.append("**命令**：")
            lines.append("```\n" + "\n".join(commands) + "\n```")
        artifact = state.get("artifact") or {}
        if artifact:
            detected = state.get("version") or ""
            fmt_note = f"pack_format {artifact['pack_format']}"
            if detected:
                fmt_note += f"，按你给的 {detected} 推算"
            lines.append(
                f"**数据包**：`{artifact['filename']}`（{artifact['bytes']} 字节，{len(artifact['files'])} 个文件，"
                f"{fmt_note}）"
            )
            for path in artifact["files"]:
                lines.append(f"- `{path}`")
        steps = draft.get("install_steps") or []
        if steps:
            lines.append("**安装步骤**：")
            for index, step in enumerate(steps, 1):
                lines.append(f"{index}. {step}")
        notes = [
            note for note in (draft.get("notes") or [])
            # 模型常自作主张提醒"没带 tag 文件，需自行补"——我们是自动生成的，这类提示会误导
            if not any(bad in str(note) for bad in ("未包含", "没有包含", "需自行补", "需要自行补", "补齐 tag", "补上 tag"))
        ]
        if notes:
            lines.append("**注意**：")
            for note in notes:
                lines.append(f"- {note}")
        problems = state.get("problems") or []
        if problems:
            lines.append(f"**静态校验**：仍有 {len(problems)} 条命令有问题（见 `problems` 字段），建议人工确认。")
        elif state.get("draft"):
            lines.append("**静态校验**：命令语法通过（白名单 + 括号配平）。")
        if state.get("error"):
            lines.append(f"（{state['error']}）")
        state["answer"] = "\n\n".join(lines) if lines else "没能生成可用内容，能把需求说得更具体一点吗？"
        state["kind"] = kind
        return {}

    # ------------------------------------------------------------------
    def build_graph(self) -> Graph:
        graph = Graph("create", max_steps=12)
        graph.add_node("retrieve", self._retrieve)
        graph.add_node("generate", self._generate)
        graph.add_node("validate", self._validate)
        graph.add_node("repair", self._repair)
        graph.add_node("package", self._package)
        graph.add_node("compose", self._compose)
        graph.set_entry("retrieve")
        graph.add_edge("retrieve", "generate")
        graph.add_edge("generate", "validate")
        graph.add_conditional(
            "validate",
            # 最多让模型改两轮，改不好就带着问题清单交付（人看得见总比静默失败强）
            lambda state: "repair"
            if state.get("problems") and int(state.get("attempts", 0)) < 2
            else "package",
            {"repair": "repair", "package": "package"},
        )
        graph.add_edge("repair", "validate")
        graph.add_edge("package", "compose")
        graph.add_edge("compose", END)
        return graph

    def run(self, question: str, session_id: str = "default") -> dict:
        started = time.perf_counter()
        kind = _guess_kind(question)
        ticks = _parse_ticks(question) if kind in {"redstone", ""} else 0
        state: dict = {
            "question": question,
            "session_id": session_id,
            "kind": kind,
            "ticks": ticks,
            "version": detect_version(question),
            "unsupported": unsupported_reason(question),
        }
        state = self.build_graph().run(state)
        result = CreateResult(
            kind=state.get("kind", ""),
            answer=state.get("answer", ""),
            artifact=state.get("artifact") or {},
            problems=state.get("problems") or [],
            generator=state.get("draft") or {},
            retrieved=state.get("retrieved", 0),
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            trace=state.get("trace", []),
        ).__dict__
        result["plan"] = state.get("plan")
        result["repaired"] = bool(state.get("repaired"))
        return result
