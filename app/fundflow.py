"""个股资金流向：今天到现在主力资金净流入（或净流出）多少，超大单 / 大单 / 中单 / 小单各自的净额，以及一分钟一个点的走势。只用标准库。

数据来自东方财富的公开行情接口（一次请求同时拿到走势和当前的累计数）：
    https://push2.eastmoney.com/api/qt/stock/fflow/kline/get?secid=<市场>.<代码>&klt=1&lmt=0&fields2=f51,f52,f53,f54,f55,f56
    每行 "2026-12-02 09:31,主力,小单,中单,大单,超大单"，都是到那一分钟为止的累计净额（元），主力 = 超大单 + 大单。
    secid 的市场：沪市是 1，深市和北交所是 0。

为什么用东方财富而不用新浪（2026-12-02 实测对比过）：
  两家都是把成交按金额分档，但东方财富按「委托单」的大小分，新浪按「每一笔成交」的大小分。
  大资金把一张大单拆成很多小额成交时，新浪会把它算进小单，结果能和东方财富差出十倍、甚至方向相反
  （中文在线 12-02：东方财富主力净流出 1.09 亿，新浪算出净流入 0.67 亿）。主流行情软件用的是按委托单的口径，所以这里只用东方财富，
  取不到时宁可不显示，也不拿新浪的数顶上——方向都可能相反的数，放上去只会误导。

这个接口对请求很敏感：短时间内请求多了会直接断开连接，机房 IP 更容易被拒。所以这里用得很克制：
  每只股票的结果缓存 45 秒（收盘后 10 分钟）；失败一次就歇 60 秒不再请求；歇着的时候如果有 5 分钟内的旧结果，先把旧的给出去并标上 stale。
  被拒绝时不换身份、不绕路去试，等它自己恢复。

「主力」只是「大额委托」的意思，不等于机构或某一类资金；这是一个统计口径，不是买卖信号。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from .quotes import QuoteError, _http_get, market_prefix

URL = ("https://push2.eastmoney.com/api/qt/stock/fflow/kline/get?secid={secid}&klt=1&lmt=0"
       "&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56&ut=b2884a393a59ad64002292a3e90d46a5")
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
SOURCE_NAME = "东方财富"
CACHE_TTL = 45.0
CLOSED_TTL = 600.0
REST_SECONDS = 60.0              # 失败之后歇多久再请求
STALE_OK = 300.0                 # 取不到新的时，多旧的结果还可以先给出去

_lock = threading.Lock()
_cache: dict[str, tuple[float, float, dict[str, Any]]] = {}     # 代码 → (到期时间, 取到的时间, 结果)
_rest_until: dict[str, float] = {}


def parse(text: str, code: str) -> dict[str, Any]:
    try:
        d = json.loads(text).get("data")
    except Exception:
        raise QuoteError("资金流向的数据格式不对，暂时取不到")
    if not isinstance(d, dict) or str(d.get("code") or "") != code:
        raise QuoteError("没有查到这只股票的资金流向", not_found=True)
    pts: list[dict[str, Any]] = []
    day = ""
    for line in d.get("klines") or []:
        f = str(line).split(",")
        if len(f) < 6 or len(f[0]) != 16:
            continue
        try:
            main, small, medium, large, sup = (float(x) for x in f[1:6])
        except ValueError:
            continue
        if abs(main - (large + sup)) > max(2.0, abs(main) * 1e-6):       # 主力应该正好等于超大单 + 大单；对不上说明列的顺序变了，这份数据不能用
            raise QuoteError("资金流向的数据格式不对，暂时取不到")
        if f[0][:10] != day:
            day, pts = f[0][:10], []                                      # 只要最新那一天的
        pts.append({"t": f[0][11:16], "main": round(main), "super": round(sup), "large": round(large), "medium": round(medium), "small": round(small)})
    if not pts:
        raise QuoteError("这只股票今天还没有资金流向数据")
    last = pts[-1]
    return {"code": code, "name": str(d.get("name") or "").replace(" ", ""), "date": day, "time": last["t"], "closed": last["t"] >= "15:00",
            "main_net": last["main"], "main_is": "超大单 + 大单",
            "tiers": [{"name": n, "net": last[k]} for n, k in (("超大单", "super"), ("大单", "large"), ("中单", "medium"), ("小单", "small"))],
            "points": pts, "source": "eastmoney", "source_name": SOURCE_NAME, "stale": False}


def get_flow(code: str) -> dict[str, Any]:
    pre = market_prefix(code)
    if pre is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码")
    mono = time.monotonic()
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > mono:
            return hit[2]
        resting = _rest_until.get("em", 0) > mono
    old = dict(hit[2], stale=True) if hit and mono - hit[1] <= STALE_OK else None
    if resting:
        if old:
            return old
        raise QuoteError("东方财富的资金流向暂时取不到（它限制了访问），过一会儿再看")
    try:
        result = parse(_http_get(URL.format(secid=("1." if pre == "sh" else "0.") + code), HEADERS, "utf-8"), code)
    except QuoteError as e:
        if e.not_found:
            raise
        if old:
            return old
        raise
    except Exception:
        with _lock:
            _rest_until["em"] = time.monotonic() + REST_SECONDS
        if old:
            return old
        raise QuoteError("东方财富的资金流向暂时取不到（它限制了访问），过一会儿再看")
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        now = time.monotonic()
        _cache[code] = (now + (CLOSED_TTL if result["closed"] else CACHE_TTL), now, result)
    return result
