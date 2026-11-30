#!/usr/bin/env bash
# 在服务器上以 root 运行（由 deploy.sh 通过 ssh 调用）。幂等：已经建好的东西不会重复建。
# 数据库连接串只在 /opt/t0journal/.env（root:t0journal 640），不会打印。
set -euo pipefail

APP=/opt/t0journal
PGPORT=54329
PSQL=(sudo -u postgres psql -p "$PGPORT" -X -v ON_ERROR_STOP=1)

id t0journal >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin t0journal
install -d -o t0journal -g t0journal "$APP" "$APP/app"
[ -x "$APP/venv/bin/python" ] || sudo -u t0journal python3 -m venv "$APP/venv"

if [ ! -f "$APP/.env" ]; then
  # 2026-11-26 起数据放在 wayne 库的 stock schema（和 rag 一样），不再有独立的 t0journal 库，所以这里不自动建库了。
  # 手工建一次：  create schema stock authorization wayne;   （在 wayne 库里）
  # 然后写 $APP/.env（root:t0journal 640）：
  #   DATABASE_URL=postgresql://wayne:密码@127.0.0.1:54329/wayne?options=-csearch_path%3Dstock
  # 表由应用启动时的迁移自动建在 stock 里；search_path 必须带上，否则表会建到 public。
  echo "provision: 缺少 $APP/.env，请按 deploy/provision.sh 里的说明手工创建（数据库在 wayne 库的 stock schema）" >&2
  exit 1
else
  echo "provision: $APP/.env 已存在，跳过"
fi
