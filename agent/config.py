"""Agent 层配置：所有路径与服务地址集中在这里，环境变量优先。

约定：``MC_AGENT_<KEY>`` 覆盖默认值，方便同一个进程切多个环境。
"""

from __future__ import annotations

import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")


def _env(key: str, default: str) -> str:
    return os.environ.get(f"MC_AGENT_{key}", default)


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(f"MC_AGENT_{key}")
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(key: str, default: int) -> int:
    raw = os.environ.get(f"MC_AGENT_{key}")
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# ---- 检索层（已有服务/索引） -------------------------------------------------
MILVUS_URI = _env("MILVUS_URI", "http://127.0.0.1:19530")
MILVUS_DB = _env("MILVUS_DB", "default")
COLLECTION = _env("COLLECTION", "mc_chunks_bgem3")
FTS_DB = _env("FTS_DB", os.path.join(DATA_DIR, "fts.sqlite3"))
PARENTS_DB = _env("PARENTS_DB", os.path.join(DATA_DIR, "parents.sqlite3"))
EMBED_BASE_URL = _env("EMBED_BASE_URL", "http://127.0.0.1:8100/v1")
EMBED_MODEL = _env("EMBED_MODEL", "bge-m3")
EMBED_KEY = _env("EMBED_KEY", "local")

# ---- 意图与问答库 -----------------------------------------------------------
INTENT_URL = _env("INTENT_URL", os.environ.get("MC_RAG_INTENT_URL", "http://127.0.0.1:8102"))
FQA_COLLECTION = _env("FQA_COLLECTION", "mc_fqa")
FQA_THRESHOLD = _env_float("FQA_THRESHOLD", 0.92)
USE_FQA = os.environ.get("MC_AGENT_USE_FQA", "1") not in ("0", "false", "False")
INTENT_THRESHOLD = _env_float("INTENT_THRESHOLD", 0.6)

# ---- 置信度阈值（决定"生成 / 承认缺口 / 直接兜底"） -------------------------
# 用命中块的稠密余弦做判据：bge-m3 上相关块普遍 0.6~0.8，无关块 0.4~0.5。
CONF_HIGH = _env_float("CONF_HIGH", 0.62)
CONF_MID = _env_float("CONF_MID", 0.52)

# ---- 检索参数 ---------------------------------------------------------------
TOP_K = _env_int("TOP_K", 6)
CANDIDATES = _env_int("CANDIDATES", 30)
MAX_PER_DOC = _env_int("MAX_PER_DOC", 2)
MAX_CHUNK_CHARS = _env_int("MAX_CHUNK_CHARS", 1200)
MAX_CONTEXT_CHARS = _env_int("MAX_CONTEXT_CHARS", 9000)

# ---- LLM --------------------------------------------------------------------
LLM_PROVIDER = _env("LLM_PROVIDER", "deepseek")
LLM_MODEL = _env("LLM_MODEL", "")  # 空 = 用 provider 默认
LLM_TEMPERATURE = _env_float("LLM_TEMPERATURE", 0.2)
LLM_MAX_TOKENS = _env_int("LLM_MAX_TOKENS", 1200)
# 空 = 用 provider 内置地址；填了就用它（自建 vLLM / 本地网关 / 压测假模型桩）
LLM_BASE_URL = _env("LLM_BASE_URL", "")

# ---- 会话与运维 -------------------------------------------------------------
LOG_FILE = _env("LOG_FILE", os.path.join(PROJECT_ROOT, "logs", "agent.log"))
MEMORY_DB = _env("MEMORY_DB", os.path.join(DATA_DIR, "agent_memory.sqlite3"))
PENDING_PATH = _env("PENDING_PATH", os.path.join(DATA_DIR, "agent_pending.jsonl"))
HISTORY_LIMIT = _env_int("HISTORY_LIMIT", 6)
SUMMARY_AFTER_TURNS = _env_int("SUMMARY_AFTER_TURNS", 8)

# ---- 服务端口 ---------------------------------------------------------------
PORT = _env_int("PORT", 8090)
HOST = _env("HOST", "127.0.0.1")

# ---- 外部数据源 -------------------------------------------------------------
MCWIKI_BASE_URL = _env("MCWIKI_BASE_URL", "https://zh.minecraft.wiki")
HTTP_TIMEOUT = _env_float("HTTP_TIMEOUT", 20.0)
MODRINTH_API = _env("MODRINTH_API", "https://api.modrinth.com/v2")
