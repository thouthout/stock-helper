#!/usr/bin/env bash
# 在服务器上以 root 运行（由 deploy.sh 通过 ssh 调用）。幂等：已经建好的东西不会重复建。
# 数据库连接串只在 /opt/t0journal/.env（root:t0journal 640），不会打印。
set -euo pipefail

APP=/opt/t0journal

id t0journal >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin t0journal
install -d -o t0journal -g t0journal "$APP" "$APP/app"
[ -x "$APP/venv/bin/python" ] || sudo -u t0journal python3 -m venv "$APP/venv"

if [ ! -f "$APP/.env" ]; then
  # 数据库不在这里建：用哪个库、哪个账号、哪个端口是你自己服务器的事，只写在 $APP/.env 里，不进仓库。
  # 手工准备一次：
  #   1. 在 PostgreSQL 里建一个库（或在已有的库里建一个 schema）和一个有权限的账号
  #   2. 写 $APP/.env（属主 root:t0journal，权限 640）：
  #        DATABASE_URL=postgresql://账号:密码@127.0.0.1:5432/库名
  #      数据放在某个 schema 里的话，在后面加上 ?options=-csearch_path%3D<schema名>，否则表会建到 public
  #      其他可选项见 README 的「可选配置」（T0_ADMIN、DASHSCOPE_API_KEY 等）
  # 表由应用启动时的迁移脚本自动建。
  echo "provision: 缺少 $APP/.env，请按 deploy/provision.sh 里的说明手工创建" >&2
  exit 1
else
  echo "provision: $APP/.env 已存在，跳过"
fi
