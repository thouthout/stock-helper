#!/usr/bin/env bash
# 账号管理的后路（平时在网页的「用户管理」里操作就行）。在服务器上执行 python -m app.users，密码在终端里交互输入，不会出现在命令行或日志里：
#   ./deploy/user.sh list                  列出所有账号（状态、角色）
#   ./deploy/user.sh add alice [--admin]   直接建一个可登录的账号
#   ./deploy/user.sh passwd alice          改密码（比如管理员自己忘了密码）
#   ./deploy/user.sh approve alice         通过申请 / 恢复停用的账号
#   ./deploy/user.sh disable alice         停用；这个人已存的数据不会删
#   ./deploy/user.sh admin alice           设为管理员（user = 改回普通用户）
#   ./deploy/user.sh remove alice          删除账号（已存的交易数据不会删）
# 账号在数据库的 account 表里，改动立刻生效，不用重启服务。数据库连接从服务器的 /opt/t0journal/.env 读。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$ROOT/deploy/deploy.env" ] && . "$ROOT/deploy/deploy.env"
HOST="${DEPLOY_HOST:-${HOST:-}}"
[ -n "$HOST" ] || { echo "没有指定服务器：把 deploy/deploy.env.example 复制成 deploy/deploy.env 并填上 DEPLOY_HOST" >&2; exit 1; }
[ $# -ge 1 ] || { sed -n '2,10p' "$0"; exit 1; }
ARGS=$(printf ' %q' "$@")
exec ssh -t "$HOST" "sudo bash -c 'cd /opt/t0journal/app && /opt/t0journal/venv/bin/python -m app.users$ARGS'"
