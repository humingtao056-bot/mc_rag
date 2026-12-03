"""排障 Agent：crash-report → 结构化证据 → 兼容性核对 → 诊断 → 修复清单。

和 QA Agent 的区别：QA 的问题是"怎么玩"，排障的问题是"为什么崩"。
后者的答案必须落在**具体模组 + 具体动作**上，所以我们先把能确定的东西
（版本、加载器、模组清单、异常类型）确定下来，再用它们去查兼容性，
最后才让模型写结论——不让模型自己"读日志猜"。
"""

from __future__ import annotations

import json
import logging

from .. import config, tools
from ..crashlog import CrashReport, explain_signatures, parse
from ..llm import chat_json, chat_text, make_client
from ..runtime import END, Graph

logger = logging.getLogger("MC_RAG.agent.setup")

SYSTEM_DIAG = """你是 Minecraft 模组/整合包排障专家。用户会给你一份**已经解析好**的崩溃摘要、
模组兼容性核对结果、以及知识库片段。

要求：
1. 只依据给到的证据下判断；证据不足就直说"需要更多信息"，并列出还需要什么（例如完整日志、
   mods 目录列表、是否用了光影）。
2. 指出最可能的**一个**主因，按可能性排序给 1–3 个候选，不要罗列一大堆。
3. 修复动作必须具体到"打开哪个文件/删除哪个 jar/改哪个配置项"，不要写"检查模组兼容性"这种空话。
4. 不要建议用户下载来源不明的文件。

只输出一个 JSON 对象：
{"cause": "一句话主因",
 "confidence": 0.0-1.0,
 "evidence": ["证据1", "证据2"],
 "suspects": [{"mod": "模组 id", "why": "为什么怀疑它"}],
 "fixes": [{"action": "动作标题", "detail": "具体怎么做", "risk": "low|medium|high"}],
 "need_more": ["还需要什么信息"]}"""


class SetupAgent:
    """崩溃日志排障。图：parse → check_mods → search_kb → diagnose → compose。"""

    def __init__(self, embed_client=None, milvus_store=None):
        self._embed = embed_client
        self._store = milvus_store
        self.graph = self._build_graph()

    # ------------------------------------------------------------ 图
    def _build_graph(self) -> Graph:
        graph = Graph("setup", max_steps=12)
        graph.add_node("parse", self._node_parse)
        graph.add_node("check_mods", self._node_check_mods)
        graph.add_node("search_kb", self._node_search_kb)
        graph.add_node("diagnose", self._node_diagnose)
        graph.add_node("compose", self._node_compose)
        graph.set_entry("parse")
        graph.add_edge("parse", "check_mods")
        graph.add_edge("check_mods", "search_kb")
        graph.add_edge("search_kb", "diagnose")
        graph.add_edge("diagnose", "compose")
        graph.add_edge("compose", END)
        return graph

    def _node_parse(self, state: dict) -> dict:
        report = parse(state.get("report", ""))
        if not report.raw_chars:
            raise ValueError("崩溃日志为空")
        state["crash"] = report
        return {"crash": report, "mods": list(report.mods.items())}

    def _node_check_mods(self, state: dict) -> dict:
        """对日志里出现的模组逐个查 Modrinth 声明的版本/加载器。

        注意：查不到（不在 Modrinth 上）不等于不兼容，所以结果是三态：
        supported / not_supported / unknown，只有明确 not_supported 才算证据。
        """
        report: CrashReport = state["crash"]
        loader = (report.loader or "").lower() or None
        checked: list[dict] = []
        suspects: list[dict] = []
        for mod_id, _version in list(state.get("mods") or [])[:12]:
            if mod_id.lower() in {"minecraft", "forge", "neoforge", "fabric", "quilt", "java"}:
                continue
            try:
                result = tools.check_mod_compat(mod_id, report.version, loader)
            except Exception as exc:  # 网络/API 失败不影响主流程
                logger.debug("兼容性查询失败 %s：%s", mod_id, exc)
                continue
            if not result.get("ok"):
                continue
            supports = result.get("supports") or {}
            versions = supports.get("game_versions") or []
            loaders = supports.get("loaders") or []
            verdict = "unknown"
            if versions and report.version:
                verdict = "supported" if report.version in versions else "not_supported"
            entry = {
                "mod": mod_id,
                "title": (result.get("project") or {}).get("title") or mod_id,
                "verdict": verdict,
                "versions": versions[:6],
                "loaders": loaders,
            }
            checked.append(entry)
            if verdict == "not_supported":
                suspects.append(
                    {
                        "mod": mod_id,
                        "why": f"该模组在 Modrinth 上声明支持 {', '.join(versions[:4]) or '（未知）'}，"
                        f"不含 {report.version}",
                    }
                )
        state["compat"] = checked
        return {"compat": checked, "suspects": suspects}

    def _node_search_kb(self, state: dict) -> dict:
        """用崩溃特征去知识库找背景资料（模组页/教程里常有已知问题与解法的记载）。"""
        report: CrashReport = state["crash"]
        keywords = [report.description, report.exception, *(report.signatures or [])]
        query = " ".join(part for part in keywords if part).strip() or "Minecraft 崩溃 启动失败"
        hits: list[dict] = []
        try:
            # search_kb 返回 {"ok", "query", "count", "ms", "hits"}，不是裸列表
            payload = tools.search_kb(query, top_k=4)
            hits = payload.get("hits") or []
        except Exception as exc:
            logger.warning("知识库检索失败：%s", exc)
        state["kb_hits"] = hits
        return {"kb_hits": hits, "kb_query": query}

    def _node_diagnose(self, state: dict) -> dict:
        report: CrashReport = state["crash"]
        compat = state.get("compat") or []
        unsupported = [item for item in compat if item["verdict"] == "not_supported"]
        kb_hits = state.get("kb_hits") or []

        evidence = [f"崩溃签名：{line}" for line in explain_signatures(report.signatures)]
        if unsupported:
            evidence.append(
                "版本不匹配：" + "，".join(f"{item['mod']}（声明支持 {', '.join(item['versions'][:3])}）" for item in unsupported)
            )
        if report.mods:
            evidence.append(f"日志中列出 {len(report.mods)} 个模组")

        kb_text = "\n\n".join(
            f"[{index + 1}] {hit.get('title', '')} › {hit.get('heading_text', '')}\n{(hit.get('text') or '')[:600]}"
            for index, hit in enumerate(kb_hits)
        ) or "（无）"

        messages = [
            {"role": "system", "content": SYSTEM_DIAG},
            {
                "role": "user",
                "content": (
                    f"## 崩溃摘要\n{report.brief()}\n\n"
                    f"## 已确认的证据\n" + ("\n".join(f"- {line}" for line in evidence) or "（无）") + "\n\n"
                    f"## 模组兼容性核对（Modrinth 声明）\n"
                    + ("\n".join(
                        f"- {item['mod']}：{item['verdict']}（versions={', '.join(item['versions'][:4]) or '?'}；loaders={', '.join(item['loaders']) or '?'}）"
                        for item in compat
                    ) or "（未能核对任何模组）")
                    + f"\n\n## 知识库片段\n{kb_text}"
                ),
            },
        ]
        diagnosis = chat_json(messages, max_tokens=900)
        state["diagnosis"] = diagnosis
        return {"diagnosis": diagnosis}

    def _node_compose(self, state: dict) -> dict:
        report: CrashReport = state["crash"]
        diagnosis = state.get("diagnosis") or {}
        lines: list[str] = ["**诊断**：" + (diagnosis.get("cause") or "证据不足，无法定位主因")]
        confidence = diagnosis.get("confidence")
        if isinstance(confidence, (int, float)):
            lines.append(f"（置信度 {confidence:.0%}）")
        suspects = diagnosis.get("suspects") or []
        if suspects:
            lines.append("\n**怀疑对象**")
            lines.extend(f"- `{item.get('mod')}`：{item.get('why')}" for item in suspects[:5])
        fixes = diagnosis.get("fixes") or []
        if fixes:
            lines.append("\n**修复步骤**")
            risk_label = {"low": "低风险", "medium": "中风险", "high": "高风险（先备份）"}
            for index, fix in enumerate(fixes[:6], 1):
                risk = risk_label.get(str(fix.get("risk", "")).lower(), "")
                suffix = f"（{risk}）" if risk else ""
                lines.append(f"{index}. **{fix.get('action') or '处理'}**{suffix}：{fix.get('detail') or ''}")
        need_more = diagnosis.get("need_more") or []
        if need_more:
            lines.append("\n**还需要的材料**")
            lines.extend(f"- {item}" for item in need_more[:5])
        if report.signatures:
            lines.append("\n**日志特征**")
            lines.extend(f"- {line}" for line in explain_signatures(report.signatures)[:4])
        return {"answer": "\n".join(lines)}

    # ------------------------------------------------------------ 对外
    def diagnose(self, report_text: str, session_id: str = "") -> dict:
        state = self.graph.run({"report": report_text, "session_id": session_id})
        crash: CrashReport = state["crash"]
        return {
            "gate": "setup",
            "answer": state.get("answer", ""),
            "confidence": float((state.get("diagnosis") or {}).get("confidence") or 0.0),
            "level": "setup",
            "crash": crash.to_dict(),
            "compat": state.get("compat") or [],
            "diagnosis": state.get("diagnosis") or {},
            "sources": [
                {
                    "index": index + 1,
                    "doc_id": hit.get("doc_id"),
                    "title": hit.get("title"),
                    "heading_text": hit.get("heading_text"),
                    "doc_type": hit.get("doc_type"),
                    "url": hit.get("url"),
                    "chars": len(hit.get("text") or ""),
                }
                for index, hit in enumerate(state.get("kb_hits") or [])
            ],
            "trace": state.get("trace") or [],
        }
