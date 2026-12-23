"""账号管理命令行工具：`python -m webapp.accounts`（阶段 2.4）。

支持：
  add             新建账号（口令通过 getpass 隐藏输入，绝不放在命令行参数里）
  list            列出账号
  set-role        修改角色（user / engineer / admin），立即吊销全部会话
  disable/enable  停用/启用账号，停用时立即吊销全部会话
  reset-password  重置口令（getpass 隐藏输入），立即吊销全部会话
  kick            立即吊销指定账号的全部会话
"""

from __future__ import annotations

import argparse
import getpass
import sys

from . import identity as I


def _need_uid(tenant: str, username: str) -> str:
    uid = I.find_user_id(tenant, username)
    if not uid:
        raise SystemExit(f"找不到用户：{tenant} / {username}")
    return uid


def _read_password(prompt: str = "新口令: ") -> str:
    p1 = getpass.getpass(prompt)
    if not p1:
        raise SystemExit("口令不能为空")
    p2 = getpass.getpass("再次输入确认: ")
    if p1 != p2:
        raise SystemExit("两次输入的口令不一致")
    return p1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m webapp.accounts", description="gongkong 账号与角色管理工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="新建用户（口令交互式隐藏输入）")
    p_add.add_argument("--tenant", default=I.DEFAULT_TENANT)
    p_add.add_argument("--username", required=True)
    p_add.add_argument("--role", choices=I.ROLES, default=I.ROLE_USER)

    p_list = sub.add_parser("list", help="列出账号")
    p_list.add_argument("--tenant", default="")

    p_role = sub.add_parser("set-role", help="修改角色并立即踢下线")
    p_role.add_argument("--tenant", default=I.DEFAULT_TENANT)
    p_role.add_argument("--username", required=True)
    p_role.add_argument("--role", choices=I.ROLES, required=True)

    for cmd_name, help_txt in (
        ("disable", "停用账号并立即踢下线"),
        ("enable", "重新启用账号"),
        ("reset-password", "重置口令并立即踢下线"),
        ("kick", "踢下线（吊销全部会话）"),
    ):
        sp = sub.add_parser(cmd_name, help=help_txt)
        sp.add_argument("--tenant", default=I.DEFAULT_TENANT)
        sp.add_argument("--username", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "add":
        pw = _read_password("初始口令: ")
        uid = I.create_user(args.tenant, args.username, pw, role=args.role)
        print(f"已创建用户 {args.tenant}/{args.username} role={args.role} user_id={uid}")
        return 0
    if args.cmd == "list":
        rows = I.list_users(args.tenant or None)
        for r in rows:
            st = "disabled" if int(r.get("disabled") or 0) else "active"
            print(f"- {r['tenant_id']}/{r['username']} role={r['role']} status={st} id={r['user_id']}")
        return 0
    if args.cmd == "set-role":
        uid = _need_uid(args.tenant, args.username)
        eff = I.set_user_role(uid, args.role)
        print(f"已将 {args.tenant}/{args.username} 角色改为 {eff}，已吊销其全部会话")
        return 0
    if args.cmd == "disable":
        uid = _need_uid(args.tenant, args.username)
        I.set_user_disabled(uid, True)
        print(f"已停用 {args.tenant}/{args.username}，已吊销其全部会话")
        return 0
    if args.cmd == "enable":
        uid = _need_uid(args.tenant, args.username)
        I.set_user_disabled(uid, False)
        print(f"已启用 {args.tenant}/{args.username}")
        return 0
    if args.cmd == "reset-password":
        uid = _need_uid(args.tenant, args.username)
        pw = _read_password("新口令: ")
        I.reset_user_password(uid, pw)
        print(f"已重置 {args.tenant}/{args.username} 口令，已吊销其全部会话")
        return 0
    if args.cmd == "kick":
        uid = _need_uid(args.tenant, args.username)
        n = I.revoke_user_sessions(uid)
        print(f"已吊销 {args.tenant}/{args.username} 的 {n} 个会话")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
