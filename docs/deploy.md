# 部署到服务器

> 从 README 挪过来的细节。这是作者自己那台服务器的实际做法（目录名、服务名还沿用项目旧名 `t0journal`），照搬前请按自己的环境改。

```bash
./deploy/deploy.sh
```

幂等：首次建 `t0journal` 系统用户、venv、systemd；以后再跑就是同步代码、装依赖、重启、健康检查。
**数据库不再自动建**：`/opt/t0journal/.env`（root:t0journal 640）要手工写好，指向 wayne 库的 `stock` schema（做法见 `deploy/provision.sh` 注释），没有它 provision 会报错停下。
旧的 `t0journal` 库和角色迁移后保留作备份，不再被使用；迁移前全库备份在服务器 `/opt/t0journal/backup-pre-move-to-wayne-stock.sql`（仅 root 可读），旧连接串备份在 `/opt/t0journal/.env.bak-t0journal`。
pip 用腾讯云镜像（`PIP_INDEX` 可覆盖）——服务账号不读 ubuntu 的 pip 配置，直连 pypi.org 在国内极慢。
**首次部署后要先建一个管理员账号**（`./deploy/user.sh add 名字 --admin`），否则没人能登录、也没人能审批。

服务器上的布局：

| 位置 | 内容 |
|---|---|
| `/opt/t0journal/app` | 代码（rsync 同步） |
| `/opt/t0journal/venv` | Python 虚拟环境 |
| `/opt/t0journal/.env` | `DATABASE_URL`（含密码） |
| `/opt/t0journal/users.conf` | 旧的白名单账号文件：2026-11-26 已导入 `account` 表，不再读取，留作备份（另有 `users.conf.bak-pre-accounts`） |
| `/etc/systemd/system/t0journal.service` | 服务，`127.0.0.1:8100`，MemoryMax 300M |
| `/etc/nginx/snippets/t0journal-locations.conf` | `/stock/t0/` 反代 + 旧地址 `/t0/` 跳转（`deploy/nginx-t0journal-locations.conf`），不做认证 |
| `/etc/nginx/sites-available/waynelu` | 在 `waynelu.cn` 的 443 块里加了一行 `include`（原文件备份 `.bak-20261125`） |

常用运维：

```bash
ssh tencent 'sudo journalctl -u t0journal -n 50 --no-pager'     # 日志（登录失败会记 ip）
ssh tencent 'sudo systemctl restart t0journal'
ssh tencent 'sudo -u postgres pg_dump -p 54329 t0journal' > t0journal-$(date +%F).sql   # 手动备份
```
