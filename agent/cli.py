"""Agent 的命令行入口：问一句 / 交互对话 / 直调工具 / 看健康。

    python -m agent.cli ask "红石中继器怎么调延迟？"
    python -m agent.cli chat
    python -m agent.cli tools
    python -m agent.cli health
    python -m agent.cli pending
"""

from __future__ import annotations

import argparse
import json
import sys

from acquire.http import FetchError
from agent import config, pending, tools
from agent.agents.qa import QAAgent
from agent.llm import ChatError, make_client, stream_text
from agent.memory import Memory
from base.logger import setup_logger, logger


def _agent(args) -> tuple[QAAgent, Memory]:
    from embed.client import EmbeddingClient
    from store.milvus import MilvusStore

    embed = EmbeddingClient(
        base_url=config.EMBED_BASE_URL, api_key=config.EMBED_KEY, model=config.EMBED_MODEL, timeout=60, retries=2
    )
    store = MilvusStore(uri=config.MILVUS_URI, db_name=config.MILVUS_DB, timeout=60, retries=2)
    intent = None
    try:
        from llm.intent import IntentClient

        intent = IntentClient(config.INTENT_URL)
        if not intent.available():
            logger.warning("意图服务不可用（%s），本次按专业问题处理", config.INTENT_URL)
            intent = None
    except Exception as exc:
        logger.warning("意图服务初始化失败：%s", exc)

    fqa = None
    if not args.no_fqa:
        try:
            from retrieve.fqa import FqaIndex

            fqa = FqaIndex(store, config.FQA_COLLECTION, threshold=config.FQA_THRESHOLD)
        except Exception as exc:
            logger.warning("FQA 索引不可用：%s", exc)

    memory = Memory(config.MEMORY_DB)
    agent = QAAgent(
        embed=embed, store=store, memory=memory, intent_client=intent, fqa_index=fqa, use_fqa=not args.no_fqa
    )
    return agent, memory


def _print_sources(sources: list[dict]) -> None:
    if not sources:
        return
    logger.info("来源：")
    for src in sources:
        heading = f" › {src['heading_text']}" if src.get("heading_text") else ""
        logger.info("  [%s] %s%s（%s，%s 字）", src["index"], src.get("title", ""), heading, src.get("doc_type", ""), src.get("chars", 0))
        if src.get("url"):
            logger.info("      %s", src["url"])


def cmd_ask(args) -> int:
    agent, _ = _agent(args)
    result = agent.run(args.question, session_id=args.session, top_k=args.top_k, doc_type=args.doc_type or "")
    logger.info(
        "gate=%s confidence=%s level=%s 检索 %.0f ms",
        result["gate"],
        result.get("confidence"),
        result.get("level", ""),
        result.get("retrieve_ms", 0.0),
    )

    if result.get("answer") is not None:
        print(result["answer"])
    elif result.get("messages"):
        if args.dry_run:
            for message in result["messages"]:
                print(f"--- {message['role']} ---")
                print(message["content"][: args.show_chars])
        else:
            client = make_client()
            for piece in stream_text(result["messages"], client=client):
                sys.stdout.write(piece)
                sys.stdout.flush()
            print()
    _print_sources(result.get("sources") or [])
    if args.show_trace:
        for step in result.get("trace", []):
            logger.info("  trace: %-16s %6.1f ms", step["node"], step["ms"])
    return 0


def cmd_chat(args) -> int:
    agent, _ = _agent(args)
    logger.info("进入交互模式（空行或 Ctrl+C 退出），session=%s", args.session)
    client = make_client()
    while True:
        try:
            question = input("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            break
        result = agent.run(question, session_id=args.session, top_k=args.top_k)
        prefix = {"fqa": "[问答库]", "rag": "[知识库]", "chitchat": "[闲聊]", "low": "[资料不足]"}.get(result["gate"], "")
        print(f"{prefix} 置信度 {result.get('confidence', 0):.3f}")
        if result.get("answer") is not None:
            print(result["answer"])
        else:
            for piece in stream_text(result["messages"], client=client):
                sys.stdout.write(piece)
                sys.stdout.flush()
            print()
        _print_sources(result.get("sources") or [])
    return 0


def cmd_tools(args) -> int:
    for schema in tools.schemas():
        fn = schema["function"]
        print(f"{fn['name']}: {fn['description']}")
        props = fn["parameters"].get("properties") or {}
        for name, spec in props.items():
            print(f"    - {name} ({spec.get('type')}): {spec.get('description', '')}")
    return 0


def cmd_tool(args) -> int:
    arguments = {}
    if args.args:
        try:
            arguments = json.loads(args.args)
        except json.JSONDecodeError as exc:
            logger.error("参数不是合法 JSON：%s", exc)
            return 1
    result = tools.call(args.name, arguments)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_health(args) -> int:
    from agent.server import AgentService

    health = AgentService().health()
    print(json.dumps(health, ensure_ascii=False, indent=2))
    return 0 if health["ok"] else 1


def cmd_pending(args) -> int:
    print(json.dumps(pending.stats(), ensure_ascii=False, indent=2))
    if args.show:
        for row in pending.load(limit=args.show):
            print(f"- {row['question']}  (置信度 {row.get('confidence')}, {row.get('reason')})")
    return 0


def cmd_diagnose(args) -> int:
    """读一份 crash-report，跑排障 Agent。"""
    import os

    from agent.agents.setup import SetupAgent

    if args.file:
        with open(args.file, encoding="utf-8", errors="replace") as handle:
            report = handle.read()
    else:
        report = sys.stdin.read()
    if len(report.strip()) < 50:
        logger.error("日志太短，像是没读到内容")
        return 1

    agent = SetupAgent()
    result = agent.diagnose(report, session_id=args.session)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    crash = result["crash"]
    print(f"环境：{crash.get('loader') or '?'} {crash.get('version') or ''} · Java {crash.get('java_version') or '?'}")
    print(f"模组：{crash.get('mod_count')} 个 · 特征：{', '.join(crash.get('signatures') or []) or '无'}")
    if result.get("compat"):
        print("兼容性：" + "，".join(f"{c['mod']}={c['verdict']}" for c in result["compat"][:8]))
    print()
    print(result.get("answer") or "（无结论）")
    if args.show_trace:
        print("\n阶段耗时：" + "，".join(f"{t['node']} {t['ms']}ms" for t in result.get("trace") or []))
    if os.environ.get("MC_AGENT_DEBUG"):
        print(json.dumps(result.get("diagnosis") or {}, ensure_ascii=False, indent=2))
    return 0


def cmd_loop(args) -> int:
    """让模型自己决定调哪些工具。"""
    from agent.agents.loop import ToolLoop

    question = args.text or " ".join(args.words or [])
    if not question.strip():
        logger.error("给个问题，比如：Sodium 在 1.21.1 的 Fabric 上能用吗")
        return 1
    result = ToolLoop().run(question, max_steps=args.max_steps)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(result.get("answer") or "（无答案）")
    if result.get("steps"):
        print("\n工具调用：")
        for step in result["steps"]:
            print(f"  [{step['round']}] {step['tool']}({json.dumps(step['args'], ensure_ascii=False)}) → {step['summary']} {step['ms']}ms")
    if args.show_sources and result.get("sources"):
        print("\n来源：")
        for src in result["sources"]:
            print(f"  [{src['index']}] {src['title']} › {src['heading_text']} ({src['doc_type']})")
    return 0


def cmd_create(args) -> int:
    """用一句话生成数据包 / 红石方案 / 命令。"""
    from agent.agents.create import CreateAgent

    question = args.text or " ".join(args.words or [])
    if not question.strip():
        logger.error("说清楚要什么，比如：做个数据包，每 5 秒给最近的玩家一个苹果")
        return 1
    agent = CreateAgent()
    result = agent.run(question, session_id=args.session)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(result.get("answer") or "（无内容）")
    art = result.get("artifact") or {}
    if art:
        print(f"\n产物：{art['file']}（{art['bytes']} 字节，{len(art.get('files') or [])} 个文件）")
    if result.get("problems"):
        print(f"\n静态校验有 {len(result['problems'])} 条待确认：")
        for item in result["problems"][:8]:
            print(f"  - [{item.get('function') or item.get('line')}] {item.get('code')} → {item.get('error')}")
    if args.show_trace:
        print("\n阶段耗时：" + "，".join(f"{t['node']} {t['ms']}ms" for t in result.get("trace") or []))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent.cli", description="MC_RAG Agent 命令行")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ask = sub.add_parser("ask", help="问一个问题")
    p_ask.add_argument("question")
    p_ask.add_argument("--session", default="cli")
    p_ask.add_argument("--top-k", type=int, default=0, dest="top_k")
    p_ask.add_argument("--doc-type", default="", dest="doc_type")
    p_ask.add_argument("--no-fqa", action="store_true", dest="no_fqa")
    p_ask.add_argument("--dry-run", action="store_true", dest="dry_run", help="只打印拼好的提示词")
    p_ask.add_argument("--show-chars", type=int, default=1500, dest="show_chars")
    p_ask.add_argument("--show-trace", action="store_true", dest="show_trace")
    p_ask.set_defaults(func=cmd_ask)

    p_chat = sub.add_parser("chat", help="交互对话")
    p_chat.add_argument("--session", default="cli")
    p_chat.add_argument("--top-k", type=int, default=0, dest="top_k")
    p_chat.add_argument("--no-fqa", action="store_true", dest="no_fqa")
    p_chat.set_defaults(func=cmd_chat)

    p_tools = sub.add_parser("tools", help="列出工具")
    p_tools.set_defaults(func=cmd_tools)

    p_tool = sub.add_parser("tool", help="直接调一个工具")
    p_tool.add_argument("name")
    p_tool.add_argument("--args", default="", help='JSON，如 {"query":"红石"}')
    p_tool.set_defaults(func=cmd_tool)

    p_health = sub.add_parser("health", help="检查依赖服务")
    p_health.set_defaults(func=cmd_health)

    p_pending = sub.add_parser("pending", help="低置信问题待办池")
    p_pending.add_argument("--show", type=int, default=0)
    p_pending.set_defaults(func=cmd_pending)

    p_diag = sub.add_parser("diagnose", help="崩溃日志排障")
    p_diag.add_argument("--file", default="", help="crash-report 文件；不给就从 stdin 读")
    p_diag.add_argument("--session", default="cli")
    p_diag.add_argument("--json", action="store_true")
    p_diag.add_argument("--show-trace", action="store_true", dest="show_trace")
    p_diag.set_defaults(func=cmd_diagnose)

    p_create = sub.add_parser("create", help="生成数据包 / 红石方案 / 命令")
    p_create.add_argument("words", nargs="*", help="需求描述，直接用空格分开也行")
    p_create.add_argument("--text", default="", help="需求描述（与位置参数等价）")
    p_create.add_argument("--session", default="cli")
    p_create.add_argument("--json", action="store_true")
    p_create.add_argument("--show-trace", action="store_true", dest="show_trace")
    p_create.set_defaults(func=cmd_create)

    p_loop = sub.add_parser("loop", help="工具自主调用（模型自己决定调哪个工具）")
    p_loop.add_argument("words", nargs="*", help="问题")
    p_loop.add_argument("--text", default="", help="问题（与位置参数等价）")
    p_loop.add_argument("--max-steps", type=int, default=4, dest="max_steps")
    p_loop.add_argument("--json", action="store_true")
    p_loop.add_argument("--show-sources", action="store_true", dest="show_sources")
    p_loop.set_defaults(func=cmd_loop)
    return parser


def main(argv: list[str] | None = None) -> int:
    setup_logger(logger_file=config.LOG_FILE)
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except FetchError as exc:
        logger.error("抓取失败：%s", exc)
        return 2
    except ChatError as exc:
        logger.error("生成失败：%s", exc)
        return 3
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
