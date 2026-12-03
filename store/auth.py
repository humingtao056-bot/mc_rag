"""账号与会话：密码哈希、登录、角色。

为什么用 SQLite 而不是 MySQL：

- 账号层只用标准库（环境里没有 pymysql/mysqlclient）；MySQL 8 默认的
  caching_sha2_password 要手写 RSA 交换，为了登录功能去实现半个 MySQL 协议不划算。
- 账号表很小（论坛起步阶段），SQLite 的 WAL + 单写事务完全够用，且和 `data/agent_memory.db`
  一样可以随时备份成一个文件。
- 接口按"存储无关"设计（`AuthStore` 只暴露方法），将来要换 MySQL 只需换实现：建
  `users` / `sessions` 两张表即可，DDL 见文件末尾 `MYSQL_DDL`。

密码存储：

- 算法 **scrypt**（`hashlib.scrypt`，stdlib 自带），每个用户独立 16 字节盐，
  n=16384 / r=8 / p=1 / dklen=32，单次约 60–120 ms，能挡住离线爆破又不至于让登录慢到难受。
- 存成自描述字符串 `scrypt$16384$8$1$<salt_b64>$<hash_b64>`，以后要换参数或换算法，
  老用户凭前缀就能验证，不需要停机迁移。
- 校验用 `hmac.compare_digest`，避免时序侧信道。

会话：

- 令牌 `secrets.token_urlsafe(32)`，**数据库只存它的 sha256**——库泄露也拿不到可用 token。
- 默认 7 天过期；每次使用若剩余不足 1 天自动续期（论坛场景用户不会天天来）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import time

from . import db as dbmod

logger = logging.getLogger("MC_RAG")

# ---------------------------------------------------------------- 参数与校验
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16

SESSION_TTL = 7 * 24 * 3600  # 7 天
SESSION_RENEW = 24 * 3600  # 剩余不足 1 天就续期

MAX_FAILED = 5  # 连续失败次数上限
LOCK_SECONDS = 15 * 60  # 锁 15 分钟

ROLES = ("user", "moderator")

# 头像先用纯色块（不做上传）：key -> (中文名, 背景色, 前景色)。故意不含纯白——页面背景就是白的。
AVATAR_COLORS: dict[str, tuple[str, str, str]] = {
    "ink": ("墨黑", "#16202b", "#ffffff"),
    "slate": ("石墨", "#475569", "#ffffff"),
    "gray": ("浅灰", "#94a3b8", "#ffffff"),
    "red": ("正红", "#dc2626", "#ffffff"),
    "orange": ("橙", "#ea580c", "#ffffff"),
    "amber": ("琥珀", "#d97706", "#ffffff"),
    "yellow": ("明黄", "#eab308", "#3f2d00"),
    "lime": ("青柠", "#65a30d", "#ffffff"),
    "green": ("绿", "#16a34a", "#ffffff"),
    "teal": ("青", "#0d9488", "#ffffff"),
    "cyan": ("天青", "#0891b2", "#ffffff"),
    "blue": ("蓝", "#2563eb", "#ffffff"),
    "indigo": ("靛", "#4f46e5", "#ffffff"),
    "violet": ("紫", "#7c3aed", "#ffffff"),
    "pink": ("玫红", "#db2777", "#ffffff"),
    "brown": ("棕", "#92400e", "#ffffff"),
}
AVATAR_KEYS = tuple(AVATAR_COLORS)


def avatar_palette() -> list[dict]:
    return [
        {"key": key, "label": label, "color": color, "fg": fg}
        for key, (label, color, fg) in AVATAR_COLORS.items()
    ]


def avatar_of(username: str) -> str:
    """没选颜色时按用户名稳定散列一个（同一个名字每次一样）。"""
    if not username:
        return "slate"
    digest = hashlib.sha1(username.encode("utf-8")).digest()
    return AVATAR_KEYS[digest[0] % len(AVATAR_KEYS)]
ROLE_LABELS = {"user": "普通用户", "moderator": "审核员"}

USERNAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fa5]{3,24}$")


class AuthError(Exception):
    """带 HTTP 语义的认证错误。"""

    def __init__(self, message: str, status: int = 400, code: str = "auth_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


# ---------------------------------------------------------------- 哈希
def hash_password(password: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=SCRYPT_DKLEN)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(digest).decode("ascii")
    return f"scrypt${n}${r}${p}${salt_b64}${hash_b64}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n_s, r_s, p_s, salt_b64, hash_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    try:
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


def validate_username(username: str) -> str:
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise AuthError("用户名需 3–24 个字符，只能是中文、字母、数字、下划线或短横线", 400, "bad_username")
    return username


def validate_password(password: str) -> str:
    if not password or len(password) < 8:
        raise AuthError("密码至少 8 位", 400, "weak_password")
    if len(password) > 128:
        raise AuthError("密码最多 128 位", 400, "weak_password")
    if password.isdigit():
        raise AuthError("密码不能是纯数字", 400, "weak_password")
    return password


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 存储
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user','moderator')),
    disabled      INTEGER NOT NULL DEFAULT 0,
    failed_count  INTEGER NOT NULL DEFAULT 0,
    locked_until  REAL NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    last_login_at REAL NOT NULL DEFAULT 0,
    avatar        TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    ua         TEXT NOT NULL DEFAULT '',
    ip         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);
"""

# 将来换 MySQL 时照这个建表（这里保留，作为"存储无关"的证明）
MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS users (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  username VARCHAR(64) NOT NULL UNIQUE,
  display_name VARCHAR(64) NOT NULL DEFAULT '',
  password_hash VARCHAR(255) NOT NULL,
  role ENUM('user','moderator') NOT NULL DEFAULT 'user',
  disabled TINYINT NOT NULL DEFAULT 0,
  failed_count INT NOT NULL DEFAULT 0,
  locked_until DOUBLE NOT NULL DEFAULT 0,
  created_at DOUBLE NOT NULL,
  last_login_at DOUBLE NOT NULL DEFAULT 0,
  avatar VARCHAR(24) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS sessions (
  token_hash CHAR(64) PRIMARY KEY,
  user_id BIGINT NOT NULL,
  created_at DOUBLE NOT NULL,
  expires_at DOUBLE NOT NULL,
  ua VARCHAR(255) NOT NULL DEFAULT '',
  ip VARCHAR(64) NOT NULL DEFAULT '',
  KEY idx_sessions_user (user_id),
  KEY idx_sessions_exp (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

# 老库补列（幂等；MySQL 与 SQLite 都跑一遍，失败就算了）
MIGRATIONS = (
    "ALTER TABLE users ADD COLUMN avatar VARCHAR(24) NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''",
)


def default_db_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get("MC_RAG_AUTH_DB") or os.path.join(root, "data", "auth.db")


def pick_backend(explicit: str | None = None) -> str:
    """mysql / sqlite。auto 时 MySQL 通则用 MySQL，否则退回 SQLite。"""
    choice = (explicit or os.environ.get("MC_RAG_AUTH_BACKEND") or "auto").lower()
    if choice in ("mysql", "sqlite"):
        return choice
    return "mysql" if dbmod.available() else "sqlite"


class AuthStore:
    def __init__(self, db_path: str | None = None, backend: str | None = None):
        self.backend = pick_backend(backend)
        self.db_path = db_path or default_db_path()
        if self.backend == "mysql":
            dbmod.ensure_schema(MYSQL_DDL)
            self._migrate()
            logger.info("账号库：MySQL（%s）", dbmod.dsn())
        else:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            with self._conn() as conn:
                conn.executescript(SCHEMA)
            self._migrate()
            logger.info("账号库：SQLite（%s）", self.db_path)

    def _migrate(self) -> None:
        """老库补列：每条用独立连接跑，列已存在时各自报错，忽略即可。"""
        for sql in MIGRATIONS:
            try:
                with self._conn() as conn:
                    conn.execute(sql)
            except Exception:  # noqa: BLE001 - duplicate column 属正常
                pass

    # -- 连接 ---------------------------------------------------------
    def _conn(self):
        if self.backend == "mysql":
            return dbmod.connect()
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    # -- 用户 ---------------------------------------------------------
    def create_user(self, username: str, password: str, role: str = "user", display_name: str = "") -> dict:
        username = validate_username(username)
        validate_password(password)
        if role not in ROLES:
            raise AuthError(f"角色只能是 {'/'.join(ROLES)}", 400, "bad_role")
        now = time.time()
        try:
            with self._conn() as conn:
                cur = conn.execute(
                    "INSERT INTO users (username, display_name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
                    (username, display_name or username, hash_password(password), role, now),
                )
                user_id = cur.lastrowid
        except (sqlite3.IntegrityError, *dbmod.INTEGRITY_ERRORS) as exc:
            raise AuthError("这个用户名已经被注册了", 409, "username_taken") from exc
        logger.info("注册新用户：%s（%s）", username, role)
        return self.get_user(user_id)

    def get_user(self, user_id: int) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._public(row) if row else None

    def find_user(self, username: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
        return self._public(row) if row else None

    def list_users(self, limit: int = 50, offset: int = 0) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM users ORDER BY id LIMIT ? OFFSET ?", (max(1, limit), max(0, offset))
            ).fetchall()
        return [self._public(row) for row in rows]

    def count_users(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
        return int(row["n"])

    def set_role(self, user_id: int, role: str) -> dict:
        if role not in ROLES:
            raise AuthError(f"角色只能是 {'/'.join(ROLES)}", 400, "bad_role")
        with self._conn() as conn:
            conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        user = self.get_user(user_id)
        if user is None:
            raise AuthError("用户不存在", 404, "no_user")
        return user

    def set_avatar(self, user_id: int, color: str) -> dict:
        key = (color or "").strip().lower()
        if key not in AVATAR_COLORS:
            raise AuthError("没有这个头像颜色", 400, "bad_avatar")
        with self._conn() as conn:
            conn.execute("UPDATE users SET avatar = ? WHERE id = ?", (key, user_id))
        user = self.get_user(user_id)
        if user is None:
            raise AuthError("用户不存在", 404, "no_user")
        return user

    def set_disabled(self, user_id: int, disabled: bool) -> dict:
        with self._conn() as conn:
            conn.execute("UPDATE users SET disabled = ? WHERE id = ?", (1 if disabled else 0, user_id))
        user = self.get_user(user_id)
        if user is None:
            raise AuthError("用户不存在", 404, "no_user")
        return user

    def change_password(self, user_id: int, old_password: str, new_password: str) -> None:
        with self._conn() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise AuthError("用户不存在", 404, "no_user")
            if not verify_password(old_password, row["password_hash"]):
                raise AuthError("原密码不对", 403, "wrong_password")
            validate_password(new_password)
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new_password), user_id)
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    # -- 登录 ---------------------------------------------------------
    def login(self, username: str, password: str, ua: str = "", ip: str = "") -> dict:
        username = (username or "").strip()
        now = time.time()
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        # 用户不存在也走一次哈希，避免"用户名是否存在"的时序差被探测
        stored = row["password_hash"] if row else hash_password("dummy-password-for-timing")
        if row and row["disabled"]:
            raise AuthError("该账号已被停用", 403, "disabled")
        if row and row["locked_until"] > now:
            wait = int(row["locked_until"] - now) // 60 + 1
            raise AuthError(f"失败次数太多，请 {wait} 分钟后再试", 429, "locked")

        ok = verify_password(password, stored)
        if not (row and ok):
            if row:
                failed = int(row["failed_count"]) + 1
                locked = now + LOCK_SECONDS if failed >= MAX_FAILED else 0
                with self._conn() as conn:
                    conn.execute(
                        "UPDATE users SET failed_count = ?, locked_until = ? WHERE id = ?",
                        (0 if locked else failed, locked, row["id"]),
                    )
                logger.warning("登录失败：%s（第 %d 次）", username, failed)
            raise AuthError("用户名或密码不对", 401, "bad_credentials")

        with self._conn() as conn:
            conn.execute(
                "UPDATE users SET failed_count = 0, locked_until = 0, last_login_at = ? WHERE id = ?",
                (now, row["id"]),
            )
        token = self._new_session(int(row["id"]), ua=ua, ip=ip)
        user = self.get_user(int(row["id"]))
        logger.info("登录成功：%s", username)
        return {"token": token, "expires_at": now + SESSION_TTL, "user": user}

    # -- 会话 ---------------------------------------------------------
    def _new_session(self, user_id: int, ua: str = "", ip: str = "") -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at, ua, ip) VALUES (?,?,?,?,?,?)",
                (_token_hash(token), user_id, now, now + SESSION_TTL, ua[:200], ip[:60]),
            )
        return token

    def session_user(self, token: str) -> dict | None:
        if not token:
            return None
        now = time.time()
        th = _token_hash(token)
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE token_hash = ?", (th,)).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (th,))
                return None
            user = conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
            if user is None or user["disabled"]:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (th,))
                return None
            # 快过期就续期，免得活跃用户被强制重登
            if row["expires_at"] - now < SESSION_RENEW:
                conn.execute("UPDATE sessions SET expires_at = ? WHERE token_hash = ?", (now + SESSION_TTL, th))
        return self._public(user)

    def logout(self, token: str) -> bool:
        if not token:
            return False
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
        return cur.rowcount > 0

    def purge_sessions(self) -> int:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (time.time(),))
        return cur.rowcount

    # -- 内部 ---------------------------------------------------------
    @staticmethod
    def _public(row) -> dict:
        avatar = (row.get("avatar") or "") if hasattr(row, "get") else ""
        avatar = avatar if avatar in AVATAR_COLORS else avatar_of(row["username"])
        label, color, fg = AVATAR_COLORS[avatar]
        return {
            "id": int(row["id"]),
            "username": row["username"],
            "display_name": row["display_name"] or row["username"],
            "role": row["role"],
            "role_label": ROLE_LABELS.get(row["role"], row["role"]),
            "disabled": bool(row["disabled"]),
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"],
            "avatar": avatar,
            "avatar_label": label,
            "avatar_color": color,
            "avatar_fg": fg,
        }
