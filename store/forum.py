"""论坛数据层：帖子、附件、审核记录（MySQL）。

为什么不在 SQLite：帖子会带附件、要按状态分页、还要留审核审计记录，数据量和使用方式都
和"几行账号"不一样。MySQL 放在 docker（`mc_rag_mysql`，3307），和语料库同一个实例。

表：

- `forum_posts`：帖子正文与状态机 `draft → reviewing → pending_admin → published / rejected`
- `forum_media`：附件（图片/文档），文件本体在 `data/media/`，库里存元数据与抽取出的文本
- `forum_reviews`：审核流水（谁审的、什么结论、为什么），agent 与管理员都写这里

状态语义：

| 状态 | 谁能看到 | 说明 |
| --- | --- | --- |
| `draft` | 作者 | 还没提交 |
| `reviewing` | 作者 | agent 正在审 |
| `pending_admin` | 作者 + 审核员 | agent 通过，等人工确认 |
| `published` | 所有人 | 已发布 |
| `rejected` | 作者 + 审核员 | 被拒（agent 或管理员），带理由 |
"""

from __future__ import annotations

import json
import time

from . import db as dbmod

SCHEMA = """
CREATE TABLE IF NOT EXISTS forum_posts (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  author_id BIGINT NOT NULL,
  title VARCHAR(200) NOT NULL,
  body MEDIUMTEXT NOT NULL,
  category VARCHAR(32) NOT NULL DEFAULT 'general',
  status ENUM('draft','reviewing','pending_admin','published','rejected') NOT NULL DEFAULT 'draft',
  review_json JSON NULL,
  reject_reason VARCHAR(500) NOT NULL DEFAULT '',
  created_at DOUBLE NOT NULL,
  updated_at DOUBLE NOT NULL,
  published_at DOUBLE NULL,
  KEY idx_status (status, updated_at),
  KEY idx_author (author_id, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS forum_media (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  owner_id BIGINT NOT NULL,
  post_id BIGINT NULL,
  kind ENUM('image','document') NOT NULL,
  filename VARCHAR(255) NOT NULL,
  mime VARCHAR(100) NOT NULL DEFAULT '',
  bytes INT NOT NULL DEFAULT 0,
  sha256 CHAR(64) NOT NULL,
  path VARCHAR(300) NOT NULL,
  width INT NOT NULL DEFAULT 0,
  height INT NOT NULL DEFAULT 0,
  extract_text MEDIUMTEXT NULL,
  created_at DOUBLE NOT NULL,
  KEY idx_post (post_id),
  KEY idx_owner (owner_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS forum_reviews (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  post_id BIGINT NOT NULL,
  reviewer VARCHAR(32) NOT NULL,
  actor_id BIGINT NULL,
  decision VARCHAR(32) NOT NULL,
  reason VARCHAR(500) NOT NULL DEFAULT '',
  payload_json JSON NULL,
  created_at DOUBLE NOT NULL,
  KEY idx_post (post_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS forum_likes (
  post_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  created_at DOUBLE NOT NULL,
  PRIMARY KEY (post_id, user_id),
  KEY idx_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS forum_favorites (
  post_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  created_at DOUBLE NOT NULL,
  PRIMARY KEY (post_id, user_id),
  KEY idx_user (user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS forum_comments (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  post_id BIGINT NOT NULL,
  author_id BIGINT NOT NULL,
  body VARCHAR(2000) NOT NULL,
  created_at DOUBLE NOT NULL,
  KEY idx_post (post_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

STATUSES = ("draft", "reviewing", "pending_admin", "published", "rejected")
STATUS_LABELS = {
    "draft": "草稿",
    "reviewing": "审核中",
    "pending_admin": "待管理员确认",
    "published": "已发布",
    "rejected": "已退回",
}
CATEGORIES = ("general", "help", "mod", "shader", "redstone", "server", "tutorial")
CATEGORY_LABELS = {
    "general": "综合讨论",
    "help": "求助",
    "mod": "模组",
    "shader": "光影",
    "redstone": "红石",
    "server": "服务器",
    "tutorial": "教程",
}


class ForumError(Exception):
    """带 HTTP 语义的业务错误。"""

    def __init__(self, message: str, status: int = 400, code: str = "forum_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _json(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def _loads(value):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


class ForumStore:
    def __init__(self) -> None:
        dbmod.ensure_schema(SCHEMA)

    # ------------------------------------------------------------ 帖子
    def create_post(
        self,
        author_id: int,
        title: str,
        body: str,
        category: str = "general",
        media_ids: list[int] | None = None,
        status: str = "reviewing",
    ) -> dict:
        title = (title or "").strip()
        body = (body or "").strip()
        if not title:
            raise ForumError("标题不能为空", 400, "empty_title")
        if len(title) > 120:
            raise ForumError("标题最多 120 字", 400, "title_too_long")
        if not body:
            raise ForumError("正文不能为空", 400, "empty_body")
        if len(body) > 20000:
            raise ForumError("正文最多 20000 字", 400, "body_too_long")
        if category not in CATEGORIES:
            raise ForumError(f"分类只能是 {'/'.join(CATEGORIES)}", 400, "bad_category")
        if status not in STATUSES:
            raise ForumError("非法状态", 400, "bad_status")

        now = time.time()
        with dbmod.connect() as conn:
            cur = conn.execute(
                "INSERT INTO forum_posts (author_id, title, body, category, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (author_id, title, body, category, status, now, now),
            )
            post_id = int(cur.lastrowid)
            if media_ids:
                placeholders = ",".join("?" for _ in media_ids)
                attached = conn.execute(
                    f"UPDATE forum_media SET post_id = ? WHERE id IN ({placeholders})"
                    " AND owner_id = ? AND post_id IS NULL",
                    (post_id, *media_ids, author_id),
                )
                if attached.rowcount != len(set(media_ids)):
                    raise ForumError("有附件不属于你或已被使用", 400, "bad_media")
        return self.get_post(post_id, viewer_id=author_id) or {}

    def get_post(self, post_id: int, viewer_id: int | None = None, is_moderator: bool = False) -> dict | None:
        with dbmod.connect() as conn:
            row = conn.execute("SELECT * FROM forum_posts WHERE id = ?", (post_id,)).fetchone()
            if row is None:
                return None
            if row["status"] != "published" and not is_moderator and viewer_id != row["author_id"]:
                raise ForumError("没有权限查看这个帖子", 403, "forbidden")
            media = conn.execute(
                "SELECT id, kind, filename, mime, bytes, width, height, path, extract_text"
                " FROM forum_media WHERE post_id = ? ORDER BY id",
                (post_id,),
            ).fetchall()
            author = conn.execute(
                "SELECT id, username, display_name, role, avatar FROM users WHERE id = ?", (row["author_id"],)
            ).fetchone()
            reviews = conn.execute(
                "SELECT reviewer, decision, reason, created_at FROM forum_reviews"
                " WHERE post_id = ? ORDER BY id",
                (post_id,),
            ).fetchall()
            counts = self._counts(conn, [int(row["id"])]).get(int(row["id"]), {})
            flags = self._viewer_flags(conn, [int(row["id"])], viewer_id).get(int(row["id"]), {})
            comments = self._comments(conn, post_id)
        post = self._public(row, counts=counts, flags=flags)
        post["author"] = (
            {
                "id": int(author["id"]),
                "username": author["username"],
                "display_name": author["display_name"] or author["username"],
                "role": author["role"],
                "avatar": author.get("avatar") or "",
            }
            if author
            else {"id": row["author_id"], "username": "?", "display_name": "已注销用户", "role": "user", "avatar": ""}
        )
        post["media"] = [self._media_public(m) for m in media]
        post["comments"] = comments
        post["reviews"] = [
            {"reviewer": r["reviewer"], "decision": r["decision"], "reason": r["reason"], "at": r["created_at"]}
            for r in reviews
        ]
        return post

    def list_posts(
        self,
        status: str | list[str] = "published",
        limit: int = 20,
        offset: int = 0,
        author_id: int | None = None,
        category: str | None = None,
        viewer_id: int | None = None,
    ) -> list[dict]:
        limits = [status] if isinstance(status, str) else list(status)
        if not limits:
            return []
        placeholders = ",".join("?" for _ in limits)
        where = [f"p.status IN ({placeholders})"]
        params: list = [*limits]
        if author_id:
            where.append("p.author_id = ?")
            params.append(author_id)
        if category:
            where.append("p.category = ?")
            params.append(category)
        sql = (
            "SELECT p.*, (SELECT COUNT(*) FROM forum_media m WHERE m.post_id = p.id) AS media_count"
            " FROM forum_posts p WHERE " + " AND ".join(where) +
            " ORDER BY p.updated_at DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(1, min(limit, 100)), max(0, offset)])
        with dbmod.connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            media_rows = []
            if rows:
                ids = [int(r["id"]) for r in rows]
                placeholders = ",".join("?" for _ in ids)
                media_rows = conn.execute(
                    f"SELECT * FROM forum_media WHERE post_id IN ({placeholders}) ORDER BY id", tuple(ids)
                ).fetchall()
        by_post: dict[int, list[dict]] = {}
        for row in media_rows:
            by_post.setdefault(int(row["post_id"]), []).append(self._media_public(row))
        ids = [int(r["id"]) for r in rows]
        with dbmod.connect() as conn:
            counts = self._counts(conn, ids)
            flags = self._viewer_flags(conn, ids, viewer_id)
            authors = {}
            if ids:
                a_marks = ",".join("?" for _ in ids)
                for row in conn.execute(
                    f"SELECT id, username, display_name, role, avatar FROM users WHERE id IN ({a_marks})", tuple(ids)
                ).fetchall():
                    authors[int(row["id"])] = {
                        "id": int(row["id"]),
                        "username": row["username"],
                        "display_name": row["display_name"] or row["username"],
                        "role": row["role"],
                        "avatar": row.get("avatar") or "",
                    }
        return [
            {
                **self._public(
                    row,
                    media_count=int(row.get("media_count") or 0),
                    counts=counts.get(int(row["id"]), {}),
                    flags=flags.get(int(row["id"]), {}),
                ),
                "media": by_post.get(int(row["id"]), []),
                "author": authors.get(int(row["author_id"]), {}),
            }
            for row in rows
        ]

    def count_posts(self, status: str | None = None) -> dict[str, int]:
        with dbmod.connect() as conn:
            if status:
                row = conn.execute("SELECT COUNT(*) AS n FROM forum_posts WHERE status = ?", (status,)).fetchone()
                return {status: int(row["n"])}
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM forum_posts GROUP BY status").fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    def set_review(self, post_id: int, review: dict, status: str, reason: str = "") -> dict:
        if status not in STATUSES:
            raise ForumError("非法状态", 400, "bad_status")
        now = time.time()
        reason = (reason or "")[:500]
        with dbmod.connect() as conn:
            conn.execute(
                "UPDATE forum_posts SET review_json = ?, status = ?, updated_at = ?,"
                " reject_reason = CASE WHEN ? = 'rejected' THEN ? ELSE reject_reason END WHERE id = ?",
                (_json(review), status, now, status, reason, post_id),
            )
            conn.execute(
                "INSERT INTO forum_reviews (post_id, reviewer, actor_id, decision, reason, payload_json, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (post_id, "agent", None, status, reason, _json(review), now),
            )
        return self.get_post(post_id, is_moderator=True) or {}

    def moderate(self, post_id: int, admin_id: int, action: str, reason: str = "") -> dict:
        if action not in ("publish", "reject"):
            raise ForumError("动作只能是 publish / reject", 400, "bad_action")
        now = time.time()
        status = "published" if action == "publish" else "rejected"
        with dbmod.connect() as conn:
            row = conn.execute("SELECT status FROM forum_posts WHERE id = ?", (post_id,)).fetchone()
            if row is None:
                raise ForumError("帖子不存在", 404, "no_post")
            if row["status"] not in ("pending_admin", "reviewing", "rejected"):
                raise ForumError("这个状态不能再审核", 409, "bad_state")
            conn.execute(
                "UPDATE forum_posts SET status = ?, reject_reason = ?, updated_at = ?,"
                " published_at = CASE WHEN ? = 'published' THEN ? ELSE published_at END WHERE id = ?",
                (status, (reason or "")[:500] if status == "rejected" else "", now, status, now, post_id),
            )
            conn.execute(
                "INSERT INTO forum_reviews (post_id, reviewer, actor_id, decision, reason, payload_json, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (post_id, "admin", admin_id, status, (reason or "")[:500], None, now),
            )
        return self.get_post(post_id, is_moderator=True) or {}

    # ------------------------------------------------------------ 附件
    def add_media(
        self,
        owner_id: int,
        kind: str,
        filename: str,
        mime: str,
        data: bytes,
        path: str,
        sha256: str,
        width: int = 0,
        height: int = 0,
        extract_text: str = "",
    ) -> dict:
        if kind not in ("image", "document"):
            raise ForumError("附件类型只能是 image / document", 400, "bad_kind")
        now = time.time()
        with dbmod.connect() as conn:
            cur = conn.execute(
                "INSERT INTO forum_media (owner_id, post_id, kind, filename, mime, bytes, sha256, path,"
                " width, height, extract_text, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    owner_id, None, kind, filename[:255], mime[:100], len(data), sha256, path,
                    width, height, (extract_text or "")[:200000], now,
                ),
            )
            media_id = int(cur.lastrowid)
        return self.get_media(media_id) or {}

    def get_media(self, media_id: int) -> dict | None:
        with dbmod.connect() as conn:
            row = conn.execute("SELECT * FROM forum_media WHERE id = ?", (media_id,)).fetchone()
        return self._media_public(row) if row else None

    def media_for_post(self, post_id: int) -> list[dict]:
        with dbmod.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM forum_media WHERE post_id = ? ORDER BY id", (post_id,)
            ).fetchall()
        return [self._media_public(row) for row in rows]

    # ------------------------------------------------------------ 互动
    def toggle_like(self, post_id: int, user_id: int) -> dict:
        return self._toggle("forum_likes", post_id, user_id, "liked")

    def toggle_favorite(self, post_id: int, user_id: int) -> dict:
        return self._toggle("forum_favorites", post_id, user_id, "favorited")

    def _toggle(self, table: str, post_id: int, user_id: int, flag: str) -> dict:
        if not user_id:
            raise ForumError("先登录再操作", 401, "unauthorized")
        with dbmod.connect() as conn:
            post = conn.execute("SELECT id, status FROM forum_posts WHERE id = ?", (post_id,)).fetchone()
            if post is None:
                raise ForumError("帖子不存在", 404, "not_found")
            if post["status"] != "published":
                raise ForumError("帖子还没发布，不能操作", 400, "not_published")
            exists = conn.execute(
                f"SELECT 1 FROM {table} WHERE post_id = ? AND user_id = ?", (post_id, user_id)
            ).fetchone()
            if exists:
                conn.execute(f"DELETE FROM {table} WHERE post_id = ? AND user_id = ?", (post_id, user_id))
                active = False
            else:
                conn.execute(
                    f"INSERT INTO {table} (post_id, user_id, created_at) VALUES (?,?,?)",
                    (post_id, user_id, time.time()),
                )
                active = True
            count = int(conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE post_id = ?", (post_id,)).fetchone()["n"])
        return {flag: active, "count": count}

    def favorites_of(self, user_id: int, limit: int = 50) -> list[dict]:
        with dbmod.connect() as conn:
            rows = conn.execute(
                "SELECT p.* FROM forum_posts p JOIN forum_favorites f ON f.post_id = p.id"
                " WHERE f.user_id = ? AND p.status = 'published' ORDER BY f.created_at DESC LIMIT ?",
                (user_id, max(1, min(limit, 100))),
            ).fetchall()
        return [self._public(row) for row in rows]

    # ------------------------------------------------------------ 评论
    def add_comment(self, post_id: int, author_id: int, body: str) -> dict:
        text = (body or "").strip()
        if not text:
            raise ForumError("评论不能为空", 400, "empty_comment")
        if len(text) > 600:
            raise ForumError("评论别超过 600 字", 400, "comment_too_long")
        if not author_id:
            raise ForumError("先登录再评论", 401, "unauthorized")
        with dbmod.connect() as conn:
            post = conn.execute("SELECT status FROM forum_posts WHERE id = ?", (post_id,)).fetchone()
            if post is None:
                raise ForumError("帖子不存在", 404, "not_found")
            if post["status"] != "published":
                raise ForumError("帖子还没发布，不能评论", 400, "not_published")
            now = time.time()
            cur = conn.execute(
                "INSERT INTO forum_comments (post_id, author_id, body, created_at) VALUES (?,?,?,?)",
                (post_id, author_id, text, now),
            )
            comment_id = int(cur.lastrowid)
            conn.execute("UPDATE forum_posts SET updated_at = ? WHERE id = ?", (now, post_id))
        return self.get_comment(comment_id)

    def get_comment(self, comment_id: int) -> dict:
        with dbmod.connect() as conn:
            row = conn.execute(
                "SELECT c.*, u.username, u.display_name, u.role, u.avatar FROM forum_comments c"
                " LEFT JOIN users u ON u.id = c.author_id WHERE c.id = ?",
                (comment_id,),
            ).fetchone()
        return self._comment_public(row)

    def list_comments(self, post_id: int, limit: int = 200) -> list[dict]:
        with dbmod.connect() as conn:
            return self._comments(conn, post_id, limit)

    def _comments(self, conn, post_id: int, limit: int = 200) -> list[dict]:
        rows = conn.execute(
            "SELECT c.*, u.username, u.display_name, u.role, u.avatar FROM forum_comments c"
            " LEFT JOIN users u ON u.id = c.author_id WHERE c.post_id = ? ORDER BY c.id LIMIT ?",
            (post_id, max(1, min(limit, 500))),
        ).fetchall()
        return [self._comment_public(r) for r in rows]

    @staticmethod
    def _comment_public(row) -> dict:
        name = row.get("display_name") or row.get("username") or "已注销用户"
        return {
            "id": int(row["id"]),
            "post_id": int(row["post_id"]),
            "author_id": int(row["author_id"]),
            "author": {"display_name": name, "username": row.get("username") or "?", "role": row.get("role") or "user",
                       "avatar": row.get("avatar") or ""},
            "body": row["body"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _counts(conn, post_ids: list[int]) -> dict[int, dict]:
        if not post_ids:
            return {}
        out = {pid: {"likes": 0, "favorites": 0, "comments": 0} for pid in post_ids}
        marks = ",".join("?" for _ in post_ids)
        for key, table in (("likes", "forum_likes"), ("favorites", "forum_favorites"), ("comments", "forum_comments")):
            rows = conn.execute(
                f"SELECT post_id, COUNT(*) AS n FROM {table} WHERE post_id IN ({marks}) GROUP BY post_id",
                tuple(post_ids),
            ).fetchall()
            for row in rows:
                out[int(row["post_id"])][key] = int(row["n"])
        return out

    @staticmethod
    def _viewer_flags(conn, post_ids: list[int], viewer_id: int | None) -> dict[int, dict]:
        out = {pid: {"liked": False, "favorited": False} for pid in post_ids}
        if not viewer_id or not post_ids:
            return out
        marks = ",".join("?" for _ in post_ids)
        for key, table in (("liked", "forum_likes"), ("favorited", "forum_favorites")):
            rows = conn.execute(
                f"SELECT post_id FROM {table} WHERE user_id = ? AND post_id IN ({marks})",
                (viewer_id, *post_ids),
            ).fetchall()
            for row in rows:
                out[int(row["post_id"])][key] = True
        return out

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _public(row, media_count: int = 0, counts: dict | None = None, flags: dict | None = None) -> dict:
        review = _loads(row.get("review_json") or None)
        counts = counts or {}
        flags = flags or {}
        return {
            "id": int(row["id"]),
            "author_id": int(row["author_id"]),
            "title": row["title"],
            "body": row["body"],
            "category": row["category"],
            "category_label": CATEGORY_LABELS.get(row["category"], row["category"]),
            "status": row["status"],
            "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "review": review,
            "reject_reason": row.get("reject_reason") or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "published_at": row.get("published_at"),
            "media_count": media_count,
            "likes": int(counts.get("likes", 0)),
            "favorites": int(counts.get("favorites", 0)),
            "comments": int(counts.get("comments", 0)),
            "liked": bool(flags.get("liked", False)),
            "favorited": bool(flags.get("favorited", False)),
            "needs_image_review": bool((review or {}).get("needs_image_review")),
        }

    @staticmethod
    def _media_public(row) -> dict:
        return {
            "id": int(row["id"]),
            "kind": row["kind"],
            "filename": row["filename"],
            "mime": row["mime"],
            "bytes": int(row["bytes"]),
            "width": int(row.get("width") or 0),
            "height": int(row.get("height") or 0),
            "path": row.get("path") or "",
            "url": f"/api/media/{int(row['id'])}",
            "extract_text": (row.get("extract_text") or "")[:4000],
            "post_id": int(row["post_id"]) if row.get("post_id") else None,
        }
