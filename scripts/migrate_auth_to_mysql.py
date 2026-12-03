r"""把 SQLite 里的账号搬到 MySQL（一次性，可重复跑）。

    $py -X utf8 scripts\migrate_auth_to_mysql.py --dry-run
    $py -X utf8 scripts\migrate_auth_to_mysql.py

做的事：读 `data/auth.db` 的 users（保留 password_hash / role / display_name / 状态），
按用户名幂等地写进 MySQL。**密码哈希直接搬**，用户不用改密码；会话不搬（重新登录即可）。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from store import db as dbmod  # noqa: E402
from store.auth import AuthStore, MYSQL_DDL, default_db_path  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", default=default_db_path())
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not dbmod.available():
        print("MySQL 不可用，先起 docker compose")
        return 1
    dbmod.ensure_schema(MYSQL_DDL)

    src = Path(args.sqlite)
    if not src.exists():
        print(f"没有找到 {src}")
        return 1

    conn = sqlite3.connect(src)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    conn.close()
    print(f"SQLite 里有 {len(rows)} 个账号")

    mysql = AuthStore(backend="mysql")
    created = skipped = 0
    for row in rows:
        existing = mysql.find_user(row["username"])
        if existing:
            print(f"  跳过 {row['username']}（MySQL 已存在，id={existing['id']}）")
            skipped += 1
            continue
        if args.dry_run:
            print(f"  将创建 {row['username']}（{row['role']}）")
            created += 1
            continue
        with dbmod.connect() as conn2:
            conn2.execute(
                "INSERT INTO users (username, display_name, password_hash, role, disabled,"
                " failed_count, locked_until, created_at, last_login_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    row["username"],
                    row["display_name"] or row["username"],
                    row["password_hash"],
                    row["role"],
                    1 if row["disabled"] else 0,
                    int(row["failed_count"] or 0),
                    float(row["locked_until"] or 0),
                    float(row["created_at"] or 0),
                    float(row["last_login_at"] or 0),
                ),
            )
        print(f"  创建 {row['username']}（{row['role']}）")
        created += 1

    print(f"\n完成：新建 {created}，跳过 {skipped}；MySQL 现有 {mysql.count_users()} 个账号")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
