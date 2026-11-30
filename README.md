# stock-helper 做T助手

给自己做 A 股日内交易（做T）用的小工具：**开盘前定规则，盘中对着规则记每一笔，收盘复盘**。自己部署，数据在自己的数据库里。

它不荐股、不预测涨跌。所有判断都是把你自己设的规则和公开行情放在一起做对照，告诉你「规则里的条件现在成不成立」「离你自己定的止损还有多远」。

![做T助手](docs/screenshots/helper.jpg)

## 适合谁

- 手里有底仓、想靠日内高抛低吸降成本，但容易上头、追高、不止损的人。
- 想把「每天做了几笔、赚了亏了多少、哪笔违反了自己的纪律」记下来回看的人。
- 想在一个页面看到持仓、仓位、大盘放量缩量，不想在几个软件之间来回切的人。

## 功能

| | |
|---|---|
| **做T助手** | 开盘前填持股数、现金、止损距离、日亏损上限，算出每笔最多做多少股、止损价在哪。盘中记每一笔，实时算盈亏（扣手续费和印花税），到止损价、用完预算、收盘前没买回都会提醒 |
| **K线指标** | 分时、5 分钟、15 分钟图，带均价线、MACD、BOLL、KDJ。按规则标出条件成立的位置，并判断今天到现在是震荡还是单边 |
| **复盘记录** | 每天盈亏和累计盈亏曲线、胜率、盈亏比，以及违反自己规则的次数 |
| **我的持仓** | 记持股数、成本价和现金，自动算市值、浮动盈亏、今日盈亏、仓位。可以手动录入，也可以上传券商截图识别 |
| **大盘概览** | 九个主要指数、沪深成交额、比昨天同一时刻放量还是缩量、涨跌家数、涨停跌停家数 |
| **AI 助手** | 用对话的方式问自己的持仓、行情、指标和做T记录。还能查龙虎榜（谁在买卖、机构和北向净额），以及把别人推荐的股票和「被集中炒作的股票」常见特征逐条对照。只读数据、默认只陈述事实，不给买卖建议。可以装技能（`SKILL.md`）：输入 `/` 选一个，助手就按那套方法分析并注明依据；每条回答下面能展开看执行过程。需要配 `DASHSCOPE_API_KEY` |
| **多账号** | 注册申请、管理员审批，各人的数据互相看不到 |

手机上也能用，页面会自适应。

<table>
<tr>
<td><img src="docs/screenshots/chart.jpg" alt="K线指标"></td>
<td><img src="docs/screenshots/journal.jpg" alt="复盘记录"></td>
</tr>
<tr>
<td align="center">K线指标</td>
<td align="center">复盘记录</td>
</tr>
</table>

![我的持仓](docs/screenshots/holdings.jpg)

截图里都是演示数据。

## 快速开始

需要 **Python 3.12** 和 **PostgreSQL 15 以上**。前端是静态页面，由后端直接提供，不用单独安装或启动。

```bash
# 1. 拉代码、装依赖
git clone https://github.com/thouthout/stock-helper.git
cd stock-helper
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. 建一个空数据库（表结构会在第一次启动时自动建好）
createdb stock_helper

# 3. 启动
DATABASE_URL=postgresql://localhost/stock_helper .venv/bin/uvicorn app.main:app --port 8100
```

第一次启动会提示「没有可用的管理员」。保持它运行，**另开一个终端**建管理员账号：

```bash
cd stock-helper
DATABASE_URL=postgresql://localhost/stock_helper .venv/bin/python -m app.users add admin --admin
```

按提示输两遍密码，然后浏览器打开 <http://localhost:8100/> 登录。

> 两点提醒：建账号要在服务启动过一次之后，否则会报表不存在；`DATABASE_URL` 按你本机的 PostgreSQL 改，有密码就写成 `postgresql://用户:密码@127.0.0.1:5432/stock_helper`。

## 怎么用

1. 在**股票管理**里搜索并添加你要做的股票。
2. 开盘前在**做T助手**里填好持股数、现金、止损距离和日亏损上限，看页面算出的每笔上限和止损价。
3. 盘中每成交一笔，点对应的按钮记下来，页面会算盈亏并提醒离止损还有多远。
4. 收盘后到**复盘记录**里填收盘价、写笔记，看这一天有没有违规。

行情来自腾讯财经和东方财富的公开接口，机器需要能访问外网。

## 可选配置

环境变量，和 `DATABASE_URL` 一样写在启动命令前面。

| 变量 | 作用 |
|---|---|
| `DASHSCOPE_API_KEY` | 通义千问的密钥。配了才能用持仓截图识别和 AI 助手，不配其他功能照常 |
| `T0_VISION_MODEL` | 截图识别、以及 AI 助手对话里带图片时用的模型，默认 `qwen3-vl-plus` |
| `T0_SKILLS_DIR` | AI 助手的技能目录，默认是项目根下的 `skills/`。一个文件夹一份 `SKILL.md`，说明见 `skills/README.md` |
| `T0_AGENT_MODEL` | AI 助手对话用的模型，默认 `qwen-plus` |
| `T0_ADMIN` | 默认管理员的账号名，默认 `admin`。一个可用的管理员都没有时，启动会把这个账号设回管理员 |
| `T0_DOCS=1` | 打开 `/docs` 接口文档页 |

## 开发

```bash
.venv/bin/pip install pytest httpx
createdb stock_helper_test          # 名字里必须带 test，测试会清空它
TEST_DATABASE_URL=postgresql://localhost/stock_helper_test .venv/bin/python -m pytest -q
```

跑测试还需要 Node.js 18 以上（几个前端脚本的单元测试用它跑）。测试不访问外网。

后端是 FastAPI，代码在 `app/`；页面在 `static/`，没有构建步骤；数据库升级脚本在 `migrations/`，启动时自动执行。

更多细节：

- [设计与接口](docs/design.md)：数据怎么存、每个接口做什么、各项规则的口径
- [账号与权限](docs/accounts.md)：注册审批、角色、登录会话、限流
- [部署到服务器](docs/deploy.md)：systemd、nginx 的实际做法

## 致谢

- 龙虎榜里营业部的「市场俗称」对照表（`app/data/youzi_seats.json`）和「被推荐的股票自查」的思路，来自开源项目 [wbh604/uzi-skill](https://github.com/wbh604/uzi-skill)（MIT License，Copyright (c) 2026 Float Future）。本项目只取用了席位名、市场俗称和风格描述，并改写成逐条对照、不下结论的形式。席位归属是市场上流传的说法，没有官方依据，也可能已经过时。

## 免责声明

本工具只做记录和规则对照，**不构成任何投资建议**。页面上的「条件成立」「可以做」只表示你自己设定的条件被满足，不代表之后会涨或会跌。买卖决定和盈亏由使用者自己负责。行情数据来自第三方公开接口，可能延迟或出错。

## License

[MIT](LICENSE)
