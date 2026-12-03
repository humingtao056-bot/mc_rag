"""账号运维小工具：建号、改角色、停用、重置密码、列人。

服务里自助注册只能拿到「普通用户」；审核员必须是手里有服务器的人来提升——
所以留一个命令行入口，不放在 HTTP 上（避免第一个注册的人就把自己提成审核员）。

用法：

    python scripts/manage_users.py create --username admin --password 'xxxx' --role moderator
    python scripts/manage_users.py list
    python scripts/manage_users.py role --username someone --role moderator
    python scripts/manage_users.py disable --username someone
    python scripts/manage_users.py enable --username someone
    python scripts/manage_users.py passwd --username someone --password 'new-pass-123'
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.logger import setup_logger  # noqa: E402
from store.auth import AuthError, AuthStore, ROLE_LABELS, ROLES  # noqa: E402

logger = setup_logger()


def _store(args) -> AuthStore:
    return AuthStore(args.db or None)


def cmd_create(args) -> int:
    store = _store(args)
    user = store.create_user(args.username, args.password, role=args.role, display_name=args.display_name or "")
    print(f"已创建：#{user['id']} {user['username']}（{user['role_label']}）")
    return 0


def cmd_list(args) -> int:
    store = _store(args)
    users = store.list_users(limit=args.limit)
    print(f"共 {store.count_users()} 个账号")
    print(f"{'id':>4}  {'用户名':<18}{'角色':<8}{'状态':<8}最近登录")
    for user in users:
        import datetime

        last = (
            datetime.datetime.fromtimestamp(user["last_login_at"]).strftime("%Y-%m-%d %H:%M")
            if user["last_login_at"]
            else "—"
        )
        state = "停用" if user["disabled"] else "正常"
        print(f"{user['id']:>4}  {user['username']:<18}{ROLE_LABELS.get(user['role'], user['role']):<8}{state:<8}{last}")
    return 0


def cmd_role(args) -> int:
    store = _store(args)
    user = store.find_user(args.username)
    if user is None:
        print(f"没有这个用户：{args.username}")
        return 1
    user = store.set_role(user["id"], args.role)
    print(f"{user['username']} 现在是「{user['role_label']}」")
    return 0


def cmd_disable(args) -> int:
    store = _store(args)
    user = store.find_user(args.username)
    if user is None:
        print(f"没有这个用户：{args.username}")
        return 1
    user = store.set_disabled(user["id"], not args.enable)
    print(f"{user['username']} 现在{'已停用' if user['disabled'] else '已启用'}")
    return 0


def cmd_passwd(args) -> int:
    store = _store(args)
    user = store.find_user(args.username)
    if user is None:
        print(f"没有这个用户：{args.username}")
        return 1
    from store.auth import hash_password, validate_password

    validate_password(args.password)
    with store._conn() as conn:  # noqa: SLF001 - 运维脚本，直接改哈希，不需要旧密码
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(args.password), user["id"]))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
    print(f"{user['username']} 的密码已重置，旧登录态全部失效")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="manage_users", description="MC_RAG 账号运维")
    parser.add_argument("--db", default="", help="auth.db 路径（默认 data/auth.db）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create", help="新建账号")
    p.add_argument("--username", required=True)
    p.add_argument("--password", required=True)
    p.add_argument("--role", choices=ROLES, default="user")
    p.add_argument("--display-name", default="", dest="display_name")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("list", help="列出账号")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("role", help="改角色")
    p.add_argument("--username", required=True)
    p.add_argument("--role", choices=ROLES, required=True)
    p.set_defaults(func=cmd_role)

    p = sub.add_parser("disable", help="停用账号（加 --enable 则恢复）")
    p.add_argument("--username", required=True)
    p.add_argument("--enable", action="store_true")
    p.set_defaults(func=cmd_disable)

    p = sub.add_parser("passwd", help="重置密码")
    p.add_argument("--username", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_passwd)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except AuthError as exc:
        print(f"失败：{exc.message}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
