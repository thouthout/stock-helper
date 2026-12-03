"""筹码分布（估算）：现在的流通筹码大致是在哪些价位买的。只用标准库。

筹码分布不是交易所公布的数据，所有软件里的筹码图都是按日 K 线估算出来的，这里用的是同一类通用算法：
  1. 取最近 250 个交易日的前复权日 K 线（腾讯：web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sz300364,day,,,250,qfq，
     每行 日期、开、收、高、低、成交量(手)）。
  2. 从最早一天往后一天天推：当天换手率 = 成交量 ÷ 流通股本；先把已有的筹码整体乘以（1 − 换手率）——等于假设每个价位的筹码按同样比例被换手，
     再把当天换手的这部分，按「三角形」摊到当天最低价 ~ 最高价之间（顶点在当天的均价，离均价越近摊得越多）。
  3. 推到今天，每个价位上剩下的就是筹码分布；最后按总量归一成百分比。

估算的局限（页面和 AI 助手都要照着说）：
  - 「按同样比例换手」是假设。长期不动的大股东实际上不换手，所以算出来会比真实情况更分散。
  - 流通股本用的是今天的数。中间有过解禁、送转的，早期那些天的换手率会有偏差。
  - 只看得到最近 250 个交易日里换过手的筹码（covered_pct）。更早买入、一直没卖的那部分成本不知道，图里没有。
  - 各家软件摊成交量的方式和回看天数不同，数字会和别的软件有出入，大致形状接近。
  - 它只是成本的估算，不是支撑位、压力位，更不是买卖信号。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from . import quotes
from .quotes import QuoteError, _http_get, _num, market_prefix

URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{n},qfq"
HEADERS = {"User-Agent": "Mozilla/5.0"}
DAYS = 250
BUCKETS = 120
MIN_DAYS = 20                    # 上市太短的不算
CACHE_TTL = 300.0
SOURCE_NAME = "按腾讯财经的日 K 线估算"

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def parse_days(text: str, sym: str) -> list[dict[str, Any]]:
    try:
        node = json.loads(text)["data"][sym]
        rows = node.get("qfqday") or node.get("day") or []          # ETF 等没有复权数据的只有 day
    except (ValueError, KeyError, TypeError, AttributeError):
        raise QuoteError("日 K 线的数据格式不对，暂时算不了筹码分布")
    out = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 6:
            continue
        o, c, h, low, v = _num(r[1]), _num(r[2]), _num(r[3]), _num(r[4]), _num(r[5])
        if min(o, c, h, low) <= 0 or v <= 0 or h < low:
            continue                                                 # 停牌的那天没有成交，筹码不动
        out.append({"date": str(r[0]), "o": o, "c": c, "h": h, "l": low, "v": v})
    return out


def compute(days: list[dict[str, Any]], float_shares: float, buckets: int = BUCKETS) -> dict[str, Any]:
    """days：按时间从早到晚的日 K（成交量单位：手）；float_shares：流通股本（股）。返回每个价位的筹码占比（%）和几个汇总数。"""
    if len(days) < MIN_DAYS or float_shares <= 0:
        raise QuoteError("上市时间太短或缺少流通股本，算不了筹码分布", not_found=True)
    lo, hi = min(d["l"] for d in days), max(d["h"] for d in days)
    if hi <= lo:
        raise QuoteError("价格没有波动，算不了筹码分布", not_found=True)
    step = (hi - lo) / buckets
    centers = [lo + step * (i + 0.5) for i in range(buckets)]
    chips = [0.0] * buckets
    for d in days:
        tr = min(d["v"] * 100 / float_shares, 1.0)
        keep = 1.0 - tr
        chips = [x * keep for x in chips]
        avg = min(max((d["o"] + d["c"] + d["h"] + d["l"]) / 4, d["l"]), d["h"])
        i0, i1 = max(int((d["l"] - lo) / step), 0), min(int((d["h"] - lo) / step), buckets - 1)
        ws = []
        for i in range(i0, i1 + 1):
            x = centers[i]
            if x <= avg:
                w = (x - d["l"]) / (avg - d["l"]) if avg > d["l"] else 1.0
            else:
                w = (d["h"] - x) / (d["h"] - avg) if d["h"] > avg else 1.0
            ws.append(max(w, 0.02))                                  # 两头也留一点，不让最高价、最低价那一格是 0
        total = sum(ws)
        for k, i in enumerate(range(i0, i1 + 1)):
            chips[i] += tr * ws[k] / total
    total = sum(chips)
    if total <= 0:
        raise QuoteError("没有成交，算不了筹码分布", not_found=True)
    pct = [x / total * 100 for x in chips]

    def at(q: float) -> float:                                       # 从低价往上累计到 q% 时的价位
        acc = 0.0
        for i, p in enumerate(pct):
            if acc + p >= q:
                return lo + step * (i + ((q - acc) / p if p > 0 else 0.5))
            acc += p
        return hi

    def band(share: float) -> dict[str, float]:
        a, b = at((100 - share) / 2), at(100 - (100 - share) / 2)
        return {"low": round(a, 3), "high": round(b, 3), "concentration": round((b - a) / (b + a) * 100, 2)}   # 集中度：数越小越集中

    return {"prices": [round(x, 3) for x in centers], "pct": [round(x, 4) for x in pct], "step": round(step, 4),
            "avg_cost": round(sum(c * p for c, p in zip(centers, pct)) / 100, 3), "band90": band(90), "band70": band(70),
            "days": len(days), "from": days[0]["date"], "to": days[-1]["date"],
            "covered_pct": round(min(total, 1.0) * 100, 1)}          # 这段时间里换过手的筹码占流通股的比例；剩下的是更早买的，成本不知道，图里没有


def profit_ratio(dist: dict[str, Any], price: float) -> float:
    """成本在 price 以下的筹码占百分之几（现价所在的那一格按位置算一部分）。"""
    half = dist["step"] / 2
    got = 0.0
    for c, p in zip(dist["prices"], dist["pct"]):
        if price >= c + half:
            got += p
        elif price > c - half:
            got += p * (price - (c - half)) / dist["step"]
    return round(min(max(got, 0.0), 100.0), 2)


def get(code: str) -> dict[str, Any]:
    pre = market_prefix(code)
    if pre is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码")
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    q = quotes.get_quote(code)
    price, mcap = float(q.get("price") or 0), float(q.get("free_mcap_yi") or 0)
    if price <= 0 or mcap <= 0:
        raise QuoteError("缺少流通市值，算不了筹码分布（ETF 没有这个数）", not_found=True)
    try:
        text = _http_get(URL.format(sym=pre + code, n=DAYS), HEADERS, "utf-8")
    except Exception:
        raise QuoteError("日 K 线暂时取不到，过一会儿再看")
    dist = compute(parse_days(text, pre + code), mcap * 1e8 / price)
    out = {"code": code, "name": q.get("name") or "", "price": price, "profit_pct": profit_ratio(dist, price), **dist, "source_name": SOURCE_NAME}
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        _cache[code] = (time.monotonic() + CACHE_TTL, out)
    return out
