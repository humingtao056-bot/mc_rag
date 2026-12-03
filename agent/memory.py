"""会话记忆：sqlite 存历史 + 可选摘要压缩。

为什么不直接用 Redis：记忆要能离线复现（评测/回放），sqlite 落盘更省心；
Redis 留给"检索结果缓存"那种可丢的数据。
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    gate        TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, id);

CREATE TABLE IF NOT EXISTS sessions (
    session_id  TEXT PRIMARY KEY,
    owner       TEXT DEFAULT '',
    title       TEXT DEFAULT '',
    summary     TEXT DEFAULT '',
    created_at  TEXT DEFAULT '',
    updated_at  TEXT NOT NULL
);
"""

MIGRATIONS = [
    ("sessions", "owner", "TEXT DEFAULT ''"),
    ("sessions", "title", "TEXT DEFAULT ''"),
    ("sessions", "created_at", "TEXT DEFAULT ''"),
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_session_id() -> str:
    """会话 id 用 UUID4：不可猜、可分布式生成，前端也能离线造。"""
    return str(uuid.uuid4())


class Memory:
    def __init__(self, db_path: str) -> None:
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.db_path = db_path
        conn = self._conn()
        try:
            conn.executescript(SCHEMA)
            self._migrate(conn)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """老库补列：sessions 原来只有 session_id/summary/updated_at。"""
        cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        for table, column, ddl in MIGRATIONS:
            if column not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        # 索引要放在补列之后建：老库没有 owner 列时先建索引会报 no such column
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner, updated_at)")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    @staticmethod
    def new_session_id() -> str:
        return new_session_id()

    # ---- 写入 -------------------------------------------------------------
    def create_session(self, owner: str, title: str = "") -> dict:
        session_id = new_session_id()
        now = _now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO sessions(session_id, owner, title, summary, created_at, updated_at)"
                " VALUES (?,?,?,'',?,?)",
                (session_id, owner, (title or "")[:60], now, now),
            )
            conn.commit()
        finally:
            conn.close()
        return {"session_id": session_id, "title": (title or "")[:60], "owner": owner, "updated_at": now, "turns": 0}

    def ensure_session(self, session_id: str, owner: str) -> None:
        """前端自己生成的会话 id（UUID）也能用：不存在就登记，存在但不属于你就别想写。"""
        if not session_id:
            return
        conn = self._conn()
        try:
            row = conn.execute("SELECT owner FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                now = _now()
                conn.execute(
                    "INSERT INTO sessions(session_id, owner, title, summary, created_at, updated_at)"
                    " VALUES (?,?,'','',?,?)",
                    (session_id, owner, now, now),
                )
            elif (row[0] or "") != (owner or ""):
                raise PermissionError("这个会话不属于当前用户")
            conn.commit()
        finally:
            conn.close()

    def rename_session(self, session_id: str, owner: str, title: str) -> dict:
        self.ensure_session(session_id, owner)
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE sessions SET title=?, updated_at=? WHERE session_id=?",
                ((title or "")[:60], _now(), session_id),
            )
            conn.commit()
        finally:
            conn.close()
        return {"session_id": session_id, "title": (title or "")[:60]}

    def delete_session(self, session_id: str, owner: str) -> dict:
        self.ensure_session(session_id, owner)
        conn = self._conn()
        try:
            conn.execute("DELETE FROM turns WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
            conn.commit()
        finally:
            conn.close()
        return {"session_id": session_id, "deleted": True}

    def add_turn(self, session_id: str, question: str, answer: str, gate: str = "", owner: str = "") -> None:
        conn = self._conn()
        try:
            now = _now()
            conn.execute(
                "INSERT INTO turns(session_id, role, content, gate, created_at) VALUES (?,?,?,?,?)",
                (session_id, "user", question, gate, now),
            )
            conn.execute(
                "INSERT INTO turns(session_id, role, content, gate, created_at) VALUES (?,?,?,?,?)",
                (session_id, "assistant", answer, gate, now),
            )
            conn.execute(
                "INSERT INTO sessions(session_id, owner, title, created_at, updated_at) VALUES (?,?,?,?,?)"
                " ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at,"
                " title=CASE WHEN sessions.title='' AND excluded.title<>'' THEN excluded.title ELSE sessions.title END",
                (session_id, owner, (question or "").strip().replace("\n", " ")[:24], now, now),
            )
            conn.commit()
        finally:
            conn.close()

    def set_summary(self, session_id: str, summary: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO sessions(session_id, summary, updated_at) VALUES (?,?,?)"
                " ON CONFLICT(session_id) DO UPDATE SET summary=excluded.summary, updated_at=excluded.updated_at",
                (session_id, summary, _now()),
            )
            conn.commit()
        finally:
            conn.close()

    # ---- 读取 -------------------------------------------------------------
    def history(self, session_id: str, limit: int = 6) -> list[dict]:
        """最近 ``limit`` 轮（一问一答算两行），按时间正序返回。"""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT role, content, gate FROM turns WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit * 2),
            ).fetchall()
        finally:
            conn.close()
        return [{"role": r[0], "content": r[1], "gate": r[2]} for r in reversed(rows)]

    def summary(self, session_id: str) -> str:
        conn = self._conn()
        try:
            row = conn.execute("SELECT summary FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        finally:
            conn.close()
        return (row[0] if row else "") or ""

    def turn_count(self, session_id: str) -> int:
        conn = self._conn()
        try:
            row = conn.execute("SELECT COUNT(*) FROM turns WHERE session_id=?", (session_id,)).fetchone()
        finally:
            conn.close()
        return int(row[0] / 2) if row else 0

    def sessions(self, limit: int = 20) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT session_id, summary, updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        finally:
            conn.close()
        return [{"session_id": r[0], "summary": r[1], "updated_at": r[2]} for r in rows]

    def list_sessions(self, owner: str, limit: int = 50) -> list[dict]:
        """某个用户名下的会话（新的在前），带轮数与标题——前端左侧列表用。"""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT session_id, title, summary, created_at, updated_at FROM sessions"
                " WHERE owner=? ORDER BY updated_at DESC LIMIT ?",
                (owner, limit),
            ).fetchall()
            counts = dict(
                conn.execute(
                    "SELECT session_id, COUNT(*)/2 FROM turns WHERE session_id IN"
                    " (SELECT session_id FROM sessions WHERE owner=?) GROUP BY session_id",
                    (owner,),
                ).fetchall()
            )
        finally:
            conn.close()
        return [
            {
                "session_id": r[0],
                "title": r[1] or "新对话",
                "summary": r[2] or "",
                "created_at": r[3] or "",
                "updated_at": r[4],
                "turns": int(counts.get(r[0], 0)),
            }
            for r in rows
        ]

    # ---- 记忆 → 提示词 ----------------------------------------------------
    def to_messages(self, session_id: str, limit: int = 6) -> list[dict]:
        """把摘要和最近几轮拼成 chat messages 前缀。"""
        msgs: list[dict] = []
        summary = self.summary(session_id)
        if summary:
            msgs.append({"role": "system", "content": f"此前对话摘要：{summary}"})
        for item in self.history(session_id, limit):
            role = "user" if item["role"] == "user" else "assistant"
            content = item["content"]
            if role == "assistant" and len(content) > 600:
                content = content[:600] + "…"
            msgs.append({"role": role, "content": content})
        return msgs

    def compress(self, session_id: str, chat_fn, keep: int = 2) -> str:
        """把较早的对话压成摘要（chat_fn(messages) -> 文本）。失败不影响主流程。"""
        history = self.history(session_id, limit=50)
        if len(history) <= keep * 2:
            return self.summary(session_id)
        older = history[: -keep * 2]
        transcript = "\n".join(f"{h['role']}: {h['content'][:300]}" for h in older)
        prompt = [
            {"role": "system", "content": "把下面的对话压缩成 3 句以内的中文摘要，保留用户的目标、结论和未完成事项。"},
            {"role": "user", "content": transcript},
        ]
        try:
            summary = chat_fn(prompt)[:800]
        except Exception:
            return self.summary(session_id)
        if summary:
            self.set_summary(session_id, summary)
        return summary


def dumps(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False)
