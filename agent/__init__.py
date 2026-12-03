"""MC_RAG 的 Agent 层（P0）。

设计原则：
    1. 不碰检索层——检索、意图、FQA 全部复用已有模块/服务，Agent 只做"决策 + 编排"
    2. 纯标准库，和主工程同一个解释器，不引入 langgraph 这类依赖
    3. 图（graph）只负责"去哪一步"，模型调用单独放在节点外，方便流式

目录：
    config.py    路径/服务地址/阈值，全部可用环境变量覆盖
    runtime.py   极小的状态图引擎（节点 + 条件边 + trace），语义对齐 LangGraph
    memory.py    会话记忆（sqlite），支持历史与摘要
    llm.py       对话客户端（复用 llm/chat.py）+ 流式 + JSON 输出
    tools.py     工具注册表：search_kb / fetch_wiki_page / check_mod_compat / list_game_versions
    pending.py   低置信度问题入待办池（数据飞轮）
    agents/qa.py 答疑 Agent 的图
    server.py    HTTP + SSE
    cli.py       命令行
"""

__all__ = ["config", "runtime", "memory", "llm", "tools", "pending", "agents", "server"]
