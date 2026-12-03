"""MySQL 连接层：一个很小的 sqlite3 风格适配器。

为什么要这层：项目里原先只有 `store/auth.py` 用 sqlite3，写法是 `conn.execute("... ?", (...))`
+ `cursor.lastrowid`。现在帖子/媒体/审核记录要进 MySQL（会持续增长、要事务和并发），
再维护两套 SQL 语法容易出错。这里把 pymysql 包一层，让 `?` 占位符和 `lastrowid` 继续可用，
上层代码基本不用改。

配置（环境变量，都有默认值）：

| 变量 | 默认 |
| --- | --- |
| `MC_RAG_MYSQL_HOST` | `127.0.0.1` |
| `MC_RAG_MYSQL_PORT` | `3307`（docker compose 里映射的端口） |
| `MC_RAG_MYSQL_USER` | `root` |
| `MC_RAG_MYSQL_PASSWORD` | `123456` |
| `MC_RAG_MYSQL_DB` | `mc_rag` |

降级：MySQL 连不上时 `available()` 返回 False，调用方可以退回 SQLite（本机演示用）。
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Iterable, Sequence

try:  # pymysql 是唯一新增的第三方依赖，装在统一的 conda 3.12 环境里
    import pymysql
    from pymysql.cursors import DictCursor
except Exception:  # noqa: BLE001 - 没装就降级，不影响 SQLite 路径
    pymysql = None
    DictCursor = None  # type: ignore[assignment]

INTEGRITY_ERRORS: tuple[type[BaseException], ...] = ()
if pymysql is not None:
    INTEGRITY_ERRORS = (pymysql.err.IntegrityError,)


def config() -> dict[str, Any]:
    return {
        "host": os.environ.get("MC_RAG_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MC_RAG_MYSQL_PORT", "3307")),
        "user": os.environ.get("MC_RAG_MYSQL_USER", "root"),
        "password": os.environ.get("MC_RAG_MYSQL_PASSWORD", "123456"),
        "database": os.environ.get("MC_RAG_MYSQL_DB", "mc_rag"),
        "charset": "utf8mb4",
    }


def dsn() -> str:
    cfg = config()
    return f"mysql://{cfg['user']}@{cfg['host']}:{cfg['port']}/{cfg['database']}"


_AVAILABLE: tuple[float, bool] | None = None
_AVAILABLE_TTL = 5.0


def available(force: bool = False) -> bool:
    """MySQL 是否可用（5 秒缓存，避免每个请求都探一次）。"""
    global _AVAILABLE
    now = time.time()
    if not force and _AVAILABLE and now - _AVAILABLE[0] < _AVAILABLE_TTL:
        return _AVAILABLE[1]
    ok = False
    if pymysql is not None:
        try:
            conn = pymysql.connect(**{**config(), "connect_timeout": 2}, cursorclass=DictCursor)
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.close()
            ok = True
        except Exception:  # noqa: BLE001 - 探活用，任何异常都算不可用
            ok = False
    _AVAILABLE = (now, ok)
    return ok


class _CursorShim:
    """把 pymysql 游标包成 sqlite3 游标的样子：fetchone/fetchall 返回 dict、支持 lastrowid。"""

    __slots__ = ("_cur",)

    def __init__(self, cur) -> None:
        self._cur = cur

    def fetchone(self) -> dict | None:
        return self._cur.fetchone()

    def fetchall(self) -> list[dict]:
        return list(self._cur.fetchall())

    def __iter__(self):
        return iter(self._cur.fetchall())

    @property
    def lastrowid(self) -> int | None:
        return self._cur.lastrowid

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


class MySQLConn:
    """最小连接包装：`with conn as c:` 结束提交（异常回滚），`c.execute(sql, params)`。"""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        if pymysql is None:
            raise RuntimeError("没有安装 pymysql（pip install pymysql）")
        self.cfg = cfg or config()
        self.raw = pymysql.connect(
            **self.cfg,
            cursorclass=DictCursor,
            autocommit=False,
            connect_timeout=5,
            read_timeout=30,
            write_timeout=30,
        )
        self._closed = False

    # -- sqlite3 风格 API -------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] | None = None) -> _CursorShim:
        if "?" in sql:
            sql = sql.replace("?", "%s")
        cur = self.raw.cursor()
        cur.execute(sql, tuple(params) if params else None)
        return _CursorShim(cur)

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> None:
        if "?" in sql:
            sql = sql.replace("?", "%s")
        with self.raw.cursor() as cur:
            cur.executemany(sql, list(seq))

    def executescript(self, script: str) -> None:
        """按分号切开逐条执行（DDL 用；MySQL 驱动不支持多语句一次执行）。"""
        for stmt in script.split(";"):
            stmt = stmt.strip()
            if stmt and not stmt.startswith("--"):
                self.execute(stmt)

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.raw.close()
            except Exception:  # noqa: BLE001 - 关连接失败不该影响业务
                pass

    # -- 上下文 ------------------------------------------------------
    def __enter__(self) -> "MySQLConn":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc_type is None:
                self.raw.commit()
            else:
                self.raw.rollback()
        finally:
            self.close()
        return False


def connect() -> MySQLConn:
    return MySQLConn()


_SCHEMA_LOCK = threading.Lock()
_SCHEMA_DONE: set[str] = set()


def ensure_schema(ddl: str) -> None:
    """幂等建表：同一份 DDL 每个进程只跑一次（不同模块的 DDL 各跑各的）。"""
    import hashlib

    key = hashlib.sha1(ddl.encode("utf-8")).hexdigest()
    if key in _SCHEMA_DONE:
        return
    with _SCHEMA_LOCK:
        if key in _SCHEMA_DONE:
            return
        with connect() as conn:
            for stmt in ddl.split(";"):
                stmt = stmt.strip()
                if not stmt:
                    continue
                head, _, rest = stmt.partition(" ")
                rest = rest.strip()
                if head.upper() == "CREATE" and rest.upper().startswith("TABLE"):
                    rest = rest[5:].lstrip()
                    if not rest.upper().startswith("IF NOT EXISTS"):
                        stmt = stmt.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1)
                conn.execute(stmt)
        _SCHEMA_DONE.add(key)
