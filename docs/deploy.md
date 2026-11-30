# 部署到服务器

> 这是一种可行的做法：一台 Linux 服务器，systemd 跑后端，nginx 做反向代理，PostgreSQL 在本机。目录名、服务名还沿用项目旧名 `t0journal`。
> 服务器是哪台、数据库在哪、用哪个域名，都属于你自己的配置，**不写在仓库里**：一部分在本机的 `deploy/deploy.env`，一部分在服务器的 `/opt/t0journal/.env`。

## 第一次部署

1. **本机**：`cp deploy/deploy.env.example deploy/deploy.env`，把 `DEPLOY_HOST` 填成 ssh 能连上的主机名或别名。
2. **服务器**：准备好数据库，写 `/opt/t0journal/.env`（属主 `root:t0journal`，权限 640）：

   ```bash
   DATABASE_URL=postgresql://账号:密码@127.0.0.1:5432/库名
   # 可选
   T0_ADMIN=你的管理员账号名
   DASHSCOPE_API_KEY=...
   ```

   数据放在某个 schema 里的话，在连接串后面加 `?options=-csearch_path%3D<schema名>`。
3. **本机**：`./deploy/deploy.sh`
4. **建第一个管理员账号**：`./deploy/user.sh add 名字 --admin`，否则没人能登录、也没人能审批。
5. **接入 nginx**（只做一次）：把 `deploy/nginx-t0journal-locations.conf` 放到 `/etc/nginx/snippets/`，`deploy/nginx-t0journal-ratelimit.conf` 放到 `/etc/nginx/conf.d/`，在你站点的 443 `server` 块里加一行 `include snippets/t0journal-locations.conf;`，然后 `nginx -t && systemctl reload nginx`。

`deploy.sh` 是幂等的：首次建 `t0journal` 系统用户、虚拟环境、systemd 服务；以后再跑就是同步代码、装依赖、重启、健康检查。

## 服务器上的布局

| 位置 | 内容 |
|---|---|
| `/opt/t0journal/app` | 代码（rsync 同步） |
| `/opt/t0journal/venv` | Python 虚拟环境 |
| `/opt/t0journal/.env` | 配置：`DATABASE_URL`（含密码）和其他可选项 |
| `/etc/systemd/system/t0journal.service` | 服务，只监听 `127.0.0.1:8100`，内存上限 300M |
| `/etc/nginx/snippets/t0journal-locations.conf` | 把 `/stock/t0/` 反向代理到后端；认证由后端自己做，nginx 不加 `auth_basic` |
| `/etc/nginx/conf.d/t0journal-ratelimit.conf` | 按 IP 限速 |

## 常用运维

把 `<服务器>` 换成你的主机名或 ssh 别名。

```bash
ssh <服务器> 'sudo journalctl -u t0journal -n 50 --no-pager'     # 日志（登录失败会记 ip）
ssh <服务器> 'sudo systemctl restart t0journal'
./deploy/user.sh list                                             # 账号管理，见 docs/accounts.md
```

备份就是备份数据库：用 `pg_dump` 导出 `DATABASE_URL` 指向的那个库（或 schema），定期做、放到别的机器上。应用本身没有自动备份。
