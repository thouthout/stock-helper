"""账号管理命令行（在服务器上运行；密码用交互输入，不会出现在命令行参数或日志里）。
平时在网页的「用户管理」里操作就行，这里是后路：比如管理员忘了密码、或者一个管理员都没有了。

  python -m app.users list                 # 列出所有账号（状态、角色）
  python -m app.users add NAME [--admin]   # 直接建一个可登录的账号，提示输入两次密码
  python -m app.users passwd NAME          # 改密码（旧的登录会话全部失效）
  python -m app.users approve NAME         # 通过申请 / 恢复停用的账号
  python -m app.users disable NAME         # 停用账号；这个人已存的数据不会删
  python -m app.users admin NAME           # 设为管理员
  python -m app.users user NAME            # 改回普通用户
  python -m app.users remove NAME          # 删除账号（这个人已存的交易数据不会删）

连哪个库看环境变量 DATABASE_URL；没设的话从 /opt/t0journal/.env（或 $T0_ENV_FILE）里读，所以在服务器上直接运行就行。
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

import psycopg
from psycopg.rows import dict_row

from . import accounts


def _ask_password() -> str:
    pw = getpass.getpass("密码（至少 %d 位）: " % accounts.MIN_PASSWORD)
    if len(pw) < accounts.MIN_PASSWORD:
        sys.exit("密码太短")
    if getpass.getpass("再输入一次: ") != pw:
        sys.exit("两次输入不一致")
    return pw


def _url_from_env_file(path: str) -> str | None:
    """从 systemd 的 EnvironmentFile（每行 KEY=VALUE）里取 DATABASE_URL；不经过 shell，值里有特殊字符也不会被改。"""
    try:
        for line in open(path, encoding="utf-8"):
            k, sep, v = line.strip().partition("=")
            if sep and k.strip() == "DATABASE_URL":
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.users", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--admin", action="store_true")
    for c in ("passwd", "approve", "disable", "admin", "user", "remove"):
        sub.add_parser(c).add_argument("name")
    sub.add_parser("list")
    a = ap.parse_args(argv)
    url = os.environ.get("DATABASE_URL") or _url_from_env_file(os.environ.get("T0_ENV_FILE", "/opt/t0journal/.env"))
    if not url:
        sys.exit("没有设置 DATABASE_URL，也没能从 .env 文件里读到")

    with psycopg.connect(url, row_factory=dict_row) as conn:
        if a.cmd == "list":
            rows = conn.execute("select user_name, status, role from account order by user_name").fetchall()
            for r in rows:
                print(f"{r['user_name']}\t{accounts.STATUS_NAME[r['status']]}\t{accounts.ROLE_NAME[r['role']]}")
            print(f"共 {len(rows)} 个账号", file=sys.stderr)
            return

        name = a.name.strip().lower()
        if not accounts.valid_name(name):
            sys.exit("用户名只能用小写字母、数字、下划线、点、减号，1~32 位，且以字母或数字开头")
        row = conn.execute("select status, role from account where user_name = %s", (name,)).fetchone()
        if a.cmd == "add":
            if row:
                sys.exit(f"{name} 已存在，改密码请用 passwd")
            conn.execute("insert into account(user_name, password_hash, status, role, decided_at, decided_by) values (%s,%s,'active',%s,now(),'cli')",
                         (name, accounts.hash_password(_ask_password()), "admin" if a.admin else "user"))
        elif not row:
            sys.exit(f"没有 {name} 这个账号")
        elif a.cmd == "passwd":
            conn.execute("update account set password_hash = %s where user_name = %s", (accounts.hash_password(_ask_password()), name))
            conn.execute("delete from login_session where user_name = %s", (name,))
        elif a.cmd == "approve":
            conn.execute("update account set status = 'active', decided_at = now(), decided_by = 'cli' where user_name = %s", (name,))
        elif a.cmd == "disable":
            conn.execute("update account set status = 'disabled', decided_at = now(), decided_by = 'cli' where user_name = %s", (name,))
            conn.execute("delete from login_session where user_name = %s", (name,))
        elif a.cmd in ("admin", "user"):
            conn.execute("update account set role = %s where user_name = %s", (a.cmd, name))
        elif a.cmd == "remove":
            conn.execute("delete from login_session where user_name = %s", (name,))
            conn.execute("delete from account where user_name = %s", (name,))
        n = conn.execute("select count(*) as n from account").fetchone()["n"]
    print(f"{a.cmd} {name}: 完成（当前 {n} 个账号）", file=sys.stderr)


if __name__ == "__main__":
    main()
