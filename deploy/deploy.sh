#!/usr/bin/env bash
# 从本机把代码发布到服务器：./deploy/deploy.sh
# 首次会建系统用户、venv、装 systemd；以后再跑就是更新代码并重启。nginx 不在这里改（见 docs/deploy.md）。
# 发布到哪台服务器写在 deploy/deploy.env 里（照 deploy.env.example 填，不进仓库）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$ROOT/deploy/deploy.env" ] && . "$ROOT/deploy/deploy.env"
HOST="${DEPLOY_HOST:-${HOST:-}}"
[ -n "$HOST" ] || { echo "没有指定服务器：把 deploy/deploy.env.example 复制成 deploy/deploy.env 并填上 DEPLOY_HOST" >&2; exit 1; }
SSH=(ssh -o BatchMode=yes "$HOST")

echo "==> 1/4 服务器初始化（幂等）"
"${SSH[@]}" 'sudo bash -s' < "$ROOT/deploy/provision.sh"

echo "==> 2/4 同步代码"
rsync -az --delete --rsync-path="sudo rsync" \
  --exclude '.venv' --exclude '__pycache__' --exclude '*.pyc' --exclude '.pytest_cache' \
  --exclude '.cache' --exclude 'tests' --exclude '.claude' --exclude 'deploy' --exclude '.env*' \
  "$ROOT/app" "$ROOT/migrations" "$ROOT/static" "$ROOT/skills" "$ROOT/requirements.txt" \
  "$HOST:/opt/t0journal/app/"
rsync -az --rsync-path="sudo rsync" "$ROOT/deploy/t0journal.service" "$HOST:/etc/systemd/system/t0journal.service"

echo "==> 3/4 装依赖、重启服务"
# 服务账号不读登录用户的 pip 配置；要用镜像就在 deploy.env 里设 PIP_INDEX
PIP_ARGS=""; [ -n "${PIP_INDEX:-}" ] && PIP_ARGS="-i '$PIP_INDEX'"
"${SSH[@]}" "sudo chown -R t0journal:t0journal /opt/t0journal/app &&
  sudo -u t0journal /opt/t0journal/venv/bin/pip install -q $PIP_ARGS -r /opt/t0journal/app/requirements.txt &&
  sudo systemctl daemon-reload && sudo systemctl enable t0journal >/dev/null 2>&1 && sudo systemctl restart t0journal"

echo "==> 4/4 健康检查"
for i in 1 2 3 4 5 6 7 8 9 10; do
  if "${SSH[@]}" 'curl -fsS http://127.0.0.1:8100/api/health' 2>/dev/null; then echo; echo "OK"; exit 0; fi
  sleep 2
done
echo "健康检查没通过，看日志： ssh $HOST 'sudo journalctl -u t0journal -n 50 --no-pager'" >&2
exit 1
