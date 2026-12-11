"""个股资金流向：今天到现在主力资金净流入（或净流出）多少，超大单 / 大单 / 中单 / 小单各自的净额，以及一分钟一个点的走势。只用标准库。

数据来自腾讯自选股的行情接口（一次请求同时拿到走势和当前的累计数）：
    https://proxy.finance.qq.com/cgi/cgi-bin/fundflow/hsfundtab?code=sz300364&type=todayFundTrend,todayFundFlow
    historyFundFlow.oneDayKlineList 是最近 50 个交易日每天的主力净额和收盘价。
    todayFundTrend.minList 每分钟一个点（time 形如 202612020930），各项都是到那一分钟为止的累计净额（元），主力 = 超大单 + 大单。

为什么用它（2026-12-02 实测对比过三家）：
  - 新浪：按每一笔成交的金额分档，和主流软件能差出十倍、甚至方向相反（中文在线 12-02：新浪算出净流入 0.67 亿，东方财富净流出 1.09 亿）。不用。
  - 东方财富：主流软件的口径，但它的资金流向接口拒绝服务器的连接，取不到。
  - 腾讯：五只股票收盘后对比，主力净额和东方财富方向全部一致，四只差 1% 左右，一只差 14%；中单、小单也接近。
    超大单和大单各自的数两家差得多（只是加起来差不多），所以这两档的细分只能当参考。
  取不到时整块不显示，不拿别的来源顶替。

访问得克制：每只股票的结果缓存 45 秒（收盘后 10 分钟）；失败一次就歇 60 秒不再请求；歇着的时候如果有 5 分钟内的旧结果，先把旧的给出去并标上 stale。

「主力」只是「大额」的意思，不等于机构或某一类资金；这是一个统计口径，不是买卖信号。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from .quotes import QuoteError, _http_get, market_prefix

URL = "https://proxy.finance.qq.com/cgi/cgi-bin/fundflow/hsfundtab?code={sym}&type=todayFundTrend,todayFundFlow,historyFundFlow&klineNeedDay=50"       # 每日的数最多给 50 个交易日（再多上游报错），不含今天
HEADERS = {"User-Agent": "Mozilla/5.0"}
SOURCE_NAME = "腾讯财经"
BUSY = "资金流向暂时取不到，过一会儿再看"
CACHE_TTL = 45.0
CLOSED_TTL = 600.0
REST_SECONDS = 60.0              # 失败之后歇多久再请求
STALE_OK = 300.0                 # 取不到新的时，多旧的结果还可以先给出去

_lock = threading.Lock()
_cache: dict[str, tuple[float, float, dict[str, Any]]] = {}     # 代码 → (到期时间, 取到的时间, 结果)
_rest_until: dict[str, float] = {}


def _num(v: Any) -> float:
    return float(str(v).strip())


def parse(text: str, code: str, slack: float = 0.0) -> dict[str, Any]:
    try:
        d = json.loads(text).get("data")
    except Exception:
        raise QuoteError("资金流向的数据格式不对，暂时取不到")
    if not isinstance(d, dict):
        raise QuoteError("没有查到这只股票的资金流向", not_found=True)
    trend, today = d.get("todayFundTrend") or {}, d.get("todayFundFlow") or {}
    if str(trend.get("stockCode") or "")[2:] != code:
        raise QuoteError("没有查到这只股票的资金流向", not_found=True)
    pts: list[dict[str, Any]] = []
    day = ""
    for r in trend.get("minList") or []:
        t = str((r or {}).get("time") or "")
        if len(t) != 12 or not t.isdigit():
            continue
        try:
            main, sup, large, medium, small = (_num(r[k]) for k in ("MainNetInflow", "SuperNetInflow", "BigNetInflow", "NormalNetInflow", "SmallNetInflow"))
        except (KeyError, ValueError):
            continue
        if abs(main - (large + sup)) > max(2.0, abs(main) * 1e-6, slack):       # 主力应该正好等于超大单 + 大单；对不上说明字段的意思变了，这份数据不能用
            raise QuoteError("资金流向的数据格式不对，暂时取不到")
        d8 = "%s-%s-%s" % (t[:4], t[4:6], t[6:8])
        if d8 != day:
            if d8 < day:
                continue
            day, pts = d8, []                                             # 只要最新那一天的
        pts.append({"t": t[8:10] + ":" + t[10:12], "main": round(main), "super": round(sup), "large": round(large), "medium": round(medium), "small": round(small)})
    if not pts:
        raise QuoteError("这只股票今天还没有资金流向数据")
    last = pts[-1]
    out = {"code": code, "name": "", "date": day, "time": last["t"], "closed": last["t"] >= "15:00",
           "main_net": last["main"], "main_is": "超大单 + 大单", "main_in": None, "main_out": None,
           "tiers": [{"name": n, "net": last[k]} for n, k in (("超大单", "super"), ("大单", "large"), ("中单", "medium"), ("小单", "small"))],
           "points": pts, "source": "tencent", "source_name": SOURCE_NAME, "stale": False}
    days: list[dict[str, Any]] = []                                       # 最近 50 个交易日每天的主力净额（不含今天），再把今天到现在的接在后面
    for r in ((d.get("historyFundFlow") or {}).get("oneDayKlineList") or []):
        try:
            dt, price = str(r["date"]), _num(r.get("price") or 0)
            if len(dt) == 10 and dt < day:
                days.append({"date": dt, "main": round(_num(r["mainNetIn"])), "price": price or None})
        except (KeyError, ValueError, TypeError):
            continue
    days.sort(key=lambda x: x["date"])
    out["days"] = days + [{"date": day, "main": last["main"], "price": None}]
    try:                                                                  # 流入、流出分开的数是另一段里的；只有和走势的最后一个点对得上（是同一时刻的）才用
        mi, mo = _num(today["mainIn"]), _num(today["mainOut"])
        if abs((mi - mo) - last["main"]) <= max(2.0, abs(last["main"]) * 0.002, slack):
            out["main_in"], out["main_out"] = round(mi), round(mo)
            out["retail_in"], out["retail_out"] = round(_num(today["retailIn"])), round(_num(today["retailOut"]))     # 散户 = 中单 + 小单
    except (KeyError, ValueError, TypeError):
        pass
    return out


def _turnover_inputs(code: str) -> tuple[float, dict[str, float], float | None, str | None]:
    """算每天换手率要用的数：流通股本（股）、每天的成交量（手）、今天到现在的换手率（上游算好的）、行情是哪天的。"""
    from . import klines, quotes                       # 放在函数里：只有这一处用得到
    q = quotes.get_quote(code)
    price, mcap = float(q.get("price") or 0), float(q.get("free_mcap_yi") or 0)
    shares = mcap * 1e8 / price if price > 0 and mcap > 0 else 0.0
    vols = {b["t"]: b["v"] for b in klines.get_kline(code, "day")["bars"]}
    return shares, vols, q.get("turnover"), q.get("quote_date")


def add_turnover(result: dict[str, Any], code: str) -> None:
    """给按天的主力净额配上当天的换手率（%）= 成交量 ÷ 流通股本。流通股本用的是今天的，中间有过解禁、送转的，早几天的会有点偏差。
    取不到就不加，不影响资金流向本身。"""
    try:
        shares, vols, today_rate, qdate = _turnover_inputs(code)
    except Exception:
        return
    for d in result.get("days") or []:
        v = vols.get(d["date"])
        if d["date"] == qdate and today_rate:
            d["turnover"] = round(float(today_rate), 2)
        elif v and shares > 0:
            d["turnover"] = round(min(v * 100 / shares * 100, 100.0), 2)


def _day_changes(code: str) -> dict[str, float]:
    """每个交易日的涨跌幅（%）：前复权日 K 的收盘价比前一天的收盘价（除权除息那天也对得上）；今天的用行情里的现价比昨收。"""
    from . import klines, quotes
    bars = klines.get_kline(code, "day")["bars"]
    out = {b["t"]: (b["c"] / a["c"] - 1) * 100 for a, b in zip(bars, bars[1:])}
    try:
        q = quotes.get_quote(code)
        if q.get("quote_date") and float(q.get("prev_close") or 0) > 0 and float(q.get("price") or 0) > 0:
            out[q["quote_date"]] = (float(q["price"]) / float(q["prev_close"]) - 1) * 100
    except Exception:
        pass
    return out


def add_changes(result: dict[str, Any], code: str) -> None:
    """给按天的主力净额配上当天的涨跌幅（%）。取不到就不加，不影响资金流向本身。"""
    try:
        chg = _day_changes(code)
    except Exception:
        return
    for d in result.get("days") or []:
        if d["date"] in chg:
            d["chg"] = round(chg[d["date"]], 2)


MARKET_SLACK = 1e9                # 指数的分钟数据里，主力和「超大单 + 大单」会差一个当天固定的数（实测 0.12 亿 ~ 2.7 亿，每天不一样，最新一分钟又对得上），相对上百亿不影响看方向；差到 10 亿以上才算格式变了
MARKET = (("sh", "000001"), ("sz", "399001"))        # 上证指数 + 深证成指 = 沪深两市（和大盘成交额同一个口径，不含北交所）


def combine(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """把沪、深两份资金流向加成一份。只加两边都有的时刻和日期，免得一边缺数时把半份当成全部。"""
    a = parts[0]
    if any(p["date"] != a["date"] for p in parts):
        raise QuoteError("沪深两市的资金流向不是同一天的，暂时取不到")
    keys = ("main", "super", "large", "medium", "small")
    by_t = [{x["t"]: x for x in p["points"]} for p in parts]
    pts = [dict({"t": t}, **{k: sum(m[t][k] for m in by_t) for k in keys}) for t in sorted(set.intersection(*(set(m) for m in by_t)))]
    if not pts:
        raise QuoteError("大盘今天还没有资金流向数据")
    last = pts[-1]
    by_d = [{x["date"]: x["main"] for x in p["days"][:-1]} for p in parts]
    days = [{"date": d, "main": sum(m[d] for m in by_d), "price": None} for d in sorted(set.intersection(*(set(m) for m in by_d)))]
    out = {"code": "market", "name": "沪深两市", "date": a["date"], "time": last["t"], "closed": last["t"] >= "15:00",
           "main_net": last["main"], "retail_net": -last["main"],          # 上游的散户净额就是主力净额的相反数（每笔成交有买就有卖） "main_is": a["main_is"], "retail_is": "中单 + 小单",
           "tiers": [{"name": n, "net": last[k]} for n, k in (("超大单", "super"), ("大单", "large"), ("中单", "medium"), ("小单", "small"))],
           "points": pts, "days": days + [{"date": a["date"], "main": last["main"], "price": None}],
           "source": "tencent", "source_name": SOURCE_NAME, "stale": False}
    same_minute = all(p["time"] == last["t"] for p in parts)       # 流入、流出分开的数是各自最新时刻的，两边不是同一分钟就不加
    for k in ("main_in", "main_out", "retail_in", "retail_out"):
        out[k] = sum(p[k] for p in parts) if same_minute and all(p.get(k) is not None for p in parts) else None
    return out


def get_market_flow() -> dict[str, Any]:
    """沪深两市合计的主力 / 散户资金（按单子大小分的统计，不是真的区分了机构和个人）。"""
    mono = time.monotonic()
    with _lock:
        hit = _cache.get("market")
        if hit and hit[0] > mono:
            return hit[2]
        resting = _rest_until.get("mk", 0) > mono
    old = dict(hit[2], stale=True) if hit and mono - hit[1] <= STALE_OK else None
    if resting:
        if old:
            return old
        raise QuoteError(BUSY)
    try:
        result = combine([parse(_http_get(URL.format(sym=pre + code), HEADERS, "utf-8"), code, MARKET_SLACK) for pre, code in MARKET])
    except Exception as e:
        with _lock:
            _rest_until["mk"] = time.monotonic() + REST_SECONDS
        if old:
            return old
        raise e if isinstance(e, QuoteError) else QuoteError(BUSY)
    now = time.monotonic()
    with _lock:
        _cache["market"] = (now + (CLOSED_TTL if result["closed"] else CACHE_TTL), now, result)
    return result


def get_flow(code: str) -> dict[str, Any]:
    pre = market_prefix(code)
    if pre is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码")
    mono = time.monotonic()
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > mono:
            return hit[2]
        resting = _rest_until.get("tx", 0) > mono
    old = dict(hit[2], stale=True) if hit and mono - hit[1] <= STALE_OK else None
    if resting:
        if old:
            return old
        raise QuoteError(BUSY)
    try:
        result = parse(_http_get(URL.format(sym=pre + code), HEADERS, "utf-8"), code)
        add_turnover(result, code)
        add_changes(result, code)
    except QuoteError as e:
        if e.not_found:
            raise
        if old:
            return old
        raise
    except Exception:
        with _lock:
            _rest_until["tx"] = time.monotonic() + REST_SECONDS
        if old:
            return old
        raise QuoteError(BUSY)
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        now = time.monotonic()
        _cache[code] = (now + (CLOSED_TTL if result["closed"] else CACHE_TTL), now, result)
    return result
