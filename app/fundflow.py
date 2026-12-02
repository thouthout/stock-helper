"""个股资金流向：今天到现在主力资金流入多少、流出多少、净流入多少，以及按单子大小分的四档各自的净额。只用标准库。

「主力资金」没有统一的定义，各家算出来的数差别很大（同一只股票同一天，新浪和东方财富能差出十倍）。
它只是「把每笔成交按金额分档，大额的那几档合起来」的一个统计口径，不等于机构或某一类资金，更不是买卖信号。
所以这里每个结果都带着 source（是谁的口径），页面和助手都要把来源说出来，不同来源的数不能混着比。

数据源（2026-12-02 在本机和服务器上实测）：
  1. 新浪财经（主用）  vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssi_ssfx_flzjtj?daima=sz301171
       r0 特大单、r1 大单、r2 小单、r3 散单，各有 _in（主动买入）和 _out（主动卖出），单位元；主力 = 特大单 + 大单。
       changeratio 是今天的涨跌幅（小数），没有时间戳——调用方要拿它和行情的涨跌幅对一下，对不上说明这还是昨天的数。
  2. 东方财富（备用）  push2.eastmoney.com/api/qt/stock/get?secid=<市场>.<代码>&fields=f135...
       f135/f136/f137 主力流入/流出/净流入，f138~f149 超大单、大单、中单、小单。沪市 secid 是 1，深市和北交所是 0。
       这个域名对请求很敏感：连续请求十几次，本机和服务器的 IP 都被断开连接了一阵，所以只做备用，而且结果缓存着用。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Any

from .quotes import BREAKER_SECONDS, CN, QuoteError, _http_get, market_prefix

UA = {"User-Agent": "Mozilla/5.0"}
SINA_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssi_ssfx_flzjtj?daima={sym}"
EM_URL = ("https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&ut=fa5fd1943c7b386f172d6893dbfba10b"
          "&fields=f57,f58,f86,f135,f136,f137,f138,f139,f140,f141,f142,f143,f144,f145,f146,f147,f148,f149")
SOURCE_NAME = {"sina": "新浪财经", "eastmoney": "东方财富"}
CACHE_TTL = 20.0

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_down_until: dict[str, float] = {}


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None                                   # 没有数据时上游给的是 "-" 或 null
    return x if x == x and abs(x) != float("inf") else None


def _pack(code: str, name: str, source: str, tiers: list[tuple[str, float | None, float | None]], main_names: tuple[str, ...],
          change_pct: float | None, quote_time: str | None) -> dict[str, Any]:
    rows = [{"name": n, "in": i, "out": o, "net": None if i is None or o is None else i - o} for n, i, o in tiers]
    main = [r for r in rows if r["name"] in main_names]
    if len(main) != len(main_names) or any(r["net"] is None or r["in"] < 0 or r["out"] < 0 for r in main):
        raise QuoteError("这只股票今天还没有资金流向数据")
    main_in, main_out = sum(r["in"] for r in main), sum(r["out"] for r in main)
    return {"code": code, "name": name.replace(" ", ""), "main_in": main_in, "main_out": main_out, "main_net": main_in - main_out,
            "main_is": " + ".join(main_names), "tiers": rows, "change_pct": change_pct, "quote_time": quote_time,
            "source": source, "source_name": SOURCE_NAME[source]}


def parse_sina(text: str, code: str) -> dict[str, Any]:
    try:
        d = json.loads(text)
    except Exception:
        raise QuoteError("资金流向的数据格式不对，暂时取不到")
    if not isinstance(d, dict) or "r0_in" not in d:
        raise QuoteError("没有查到这只股票的资金流向", not_found=True)
    cr = _num(d.get("changeratio"))
    tiers = [(n, _num(d.get(k + "_in")), _num(d.get(k + "_out"))) for n, k in (("特大单", "r0"), ("大单", "r1"), ("小单", "r2"), ("散单", "r3"))]
    return _pack(code, str(d.get("name") or ""), "sina", tiers, ("特大单", "大单"), None if cr is None else round(cr * 100, 2), None)


def parse_eastmoney(text: str, code: str) -> dict[str, Any]:
    try:
        d = json.loads(text).get("data")
    except Exception:
        raise QuoteError("资金流向的数据格式不对，暂时取不到")
    if not isinstance(d, dict) or str(d.get("f57") or "") != code:
        raise QuoteError("没有查到这只股票的资金流向", not_found=True)
    tiers = [(n, _num(d.get(a)), _num(d.get(b))) for n, a, b in (("超大单", "f138", "f139"), ("大单", "f141", "f142"), ("中单", "f144", "f145"), ("小单", "f147", "f148"))]
    ts = _num(d.get("f86"))
    return _pack(code, str(d.get("f58") or ""), "eastmoney", tiers, ("超大单", "大单"), None,
                 datetime.fromtimestamp(ts, CN).isoformat() if ts and ts > 0 else None)


def _fetch_sina(code: str) -> dict[str, Any]:
    return parse_sina(_http_get(SINA_URL.format(sym=market_prefix(code) + code), {"Referer": "https://finance.sina.com.cn", **UA}, "gbk"), code)   # type: ignore[operator]


def _fetch_eastmoney(code: str) -> dict[str, Any]:
    return parse_eastmoney(_http_get(EM_URL.format(secid=("1." if market_prefix(code) == "sh" else "0.") + code),
                                     {"Referer": "https://quote.eastmoney.com/", **UA}, "utf-8"), code)


def get_flow(code: str) -> dict[str, Any]:
    """先问新浪；它不通（网络、格式）才问东方财富。上游明确说没有这只股票就直接报错。结果里带着是谁的口径。"""
    if market_prefix(code) is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码")
    mono = time.monotonic()
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > mono:
            return hit[1]
        sources = [s for s in (("sina", _fetch_sina), ("eastmoney", _fetch_eastmoney)) if _down_until.get(s[0], 0) <= mono]
    last: QuoteError | None = None
    for name, fn in sources or [("sina", _fetch_sina)]:
        try:
            result = fn(code)
        except QuoteError as e:
            if e.not_found:
                raise
            last = e
        except Exception:
            last = QuoteError("资金流向暂时取不到")
            with _lock:
                _down_until[name] = time.monotonic() + BREAKER_SECONDS
        else:
            with _lock:
                if len(_cache) > 500:
                    _cache.clear()
                _cache[code] = (time.monotonic() + CACHE_TTL, result)
            return result
    raise last or QuoteError("资金流向暂时取不到")


# ---------------------------------------------------------------- 当天的走势（一分钟一个点）
TREND_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssx_ggzj_fszs?daima={sym}&num=300"      # 不带 num 只给最近 60 分钟；一天最多 241 分钟
TREND_TTL = 30.0
MIN_RATIO = 0.002                # 净额占成交额的比例小于这个数时，用它反推成交额会很不准，改用别的办法估


def parse_trend(text: str, code: str) -> dict[str, Any]:
    """新浪的分时资金流向：[条数, [每分钟一行，最新的在前]]。每行是到那一分钟为止的累计：
        inamount / outamount   全部单子的主动买入 / 主动卖出（元）
        netamount              全部单子的净额 = 买入 − 卖出
        ratioamount            净额 ÷ 成交额
        r0_ratio / r3_ratio    特大单净额、散单净额 各占成交额的比例
    所以特大单净额 = r0_ratio × 成交额，成交额 = netamount ÷ ratioamount（已用当天收盘的数核对过，和汇总接口的特大单净额一致）。
    大单（主力的另一半）在这个接口里没有单独的数，所以走势只能画特大单和全部单子两条线，画不出「主力 = 特大单 + 大单」那条。"""
    try:
        d = json.loads(text)
        rows = d[1] if isinstance(d, list) and len(d) == 2 and isinstance(d[1], list) else None
    except Exception:
        rows = None
    if rows is None:
        raise QuoteError("资金流向走势的数据格式不对，暂时取不到")
    if not rows:
        raise QuoteError("这只股票今天还没有资金流向走势")
    raw = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        t, net, ratio, r0, r3 = str(r.get("ticktime") or "")[:5], _num(r.get("netamount")), _num(r.get("ratioamount")), _num(r.get("r0_ratio")), _num(r.get("r3_ratio"))
        gross = (_num(r.get("inamount")) or 0) + (_num(r.get("outamount")) or 0)
        if len(t) != 5 or t[2] != ":" or net is None or t > "15:00":
            continue
        raw.append({"t": t, "net": net, "ratio": ratio, "r0": r0, "r3": r3, "gross": gross, "price": _num(r.get("trade")), "day": str(r.get("opendate") or "")})
    if not raw:
        raise QuoteError("这只股票今天还没有资金流向走势")
    day = max(x["day"] for x in raw)                       # 万一混进了前一天的行：只要最新那一天的
    raw = sorted((x for x in raw if x["day"] == day), key=lambda x: x["t"])
    # 成交额：净额占比够大时直接反推；太小时（净额接近 0）用「买入 + 卖出」乘上当天这两者的典型倍数来估
    factors = sorted(x["net"] / x["ratio"] / x["gross"] for x in raw if x["ratio"] and abs(x["ratio"]) >= MIN_RATIO and x["gross"] > 0)
    k = factors[len(factors) // 2] if factors else 1.0
    pts = []
    for x in raw:
        turnover = x["net"] / x["ratio"] if x["ratio"] and abs(x["ratio"]) >= MIN_RATIO else x["gross"] * k
        pts.append({"t": x["t"], "net": round(x["net"]), "big": None if x["r0"] is None else round(x["r0"] * turnover),
                    "small": None if x["r3"] is None else round(x["r3"] * turnover), "price": x["price"]})
    return {"code": code, "date": day, "points": pts, "source": "sina", "source_name": SOURCE_NAME["sina"],
            "lines": {"big": "特大单净额", "net": "全部单子净额", "small": "散单净额"}}


def get_trend(code: str) -> dict[str, Any]:
    if market_prefix(code) is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码")
    key = "trend:" + code
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    try:
        text = _http_get(TREND_URL.format(sym=market_prefix(code) + code), {"Referer": "https://finance.sina.com.cn", **UA}, "gbk")     # type: ignore[operator]
    except Exception:
        raise QuoteError("资金流向走势暂时取不到")
    result = parse_trend(text, code)
    with _lock:
        _cache[key] = (time.monotonic() + TREND_TTL, result)
    return result
