"""一只股票今天到现在的换手率，和昨天同一时刻、昨天全天的比。

数据来自腾讯财经的公开接口（和大盘成交额用的是同一个）：
  web.ifzq.gtimg.cn/appstock/app/day/query?code=sz300364   最近 5 个交易日的分时，每行 "HHMM 价格 累计成交量(手) 累计成交额"
换手率 = 累计成交量 ÷ 流通股本。流通股本 = 流通市值 ÷ 现价，用的是今天的，所以今天和昨天的换手率之比就等于成交量之比。
只陈述"比昨天同一时刻多了还是少了"，不代表之后的涨跌。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from . import quotes
from .quotes import QuoteError, _http_get

UA = {"User-Agent": "Mozilla/5.0"}
CACHE_TTL = 20.0                 # 秒：分时一分钟才多一行
CLOSED_TTL = 600.0               # 收盘后数字不再变
EST_FROM = "0935"                # 这个时间之前不估全天
BAD = "分时成交量的数据格式不对，暂时比不了"

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _rows(day: dict[str, Any]) -> list[tuple[str, float]]:
    """一天的分时 → [(HHMM, 累计成交量(手))]。15:00 以后的盘后成交不算。"""
    out = []
    for line in day.get("data") or []:
        p = str(line).split()
        if len(p) < 3 or len(p[0]) != 4 or not p[0].isdigit() or p[0] > "1500":
            continue
        vol = float(p[2])
        if vol < 0:
            raise ValueError("negative volume")
        out.append((p[0], vol))
    return out


def _ymd(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def parse(text: str, sym: str) -> dict[str, Any]:
    """今天到现在的累计成交量、昨天同一时刻的、昨天全天的（单位：手）。"""
    try:
        days = json.loads(text)["data"][sym]["data"]
        today, prev = days[0], days[1]
        t, y = _rows(today), _rows(prev)
        date, pdate = str(today["date"]), str(prev["date"])
        if not t or not y or not all(len(d) == 8 and d.isdigit() for d in (date, pdate)):
            raise ValueError("empty")
        hm, vol = t[-1]
        same = [v for h, v in y if h <= hm]
        prev_same, prev_full = (same[-1] if same else 0.0), y[-1][1]
        # 估全天 = 昨天全天 × 今天到现在 ÷ 昨天同一时刻：只是按昨天的节奏外推，不是预测；开盘头几分钟比例不稳，不给；收盘后不用估
        est = prev_full * vol / prev_same if prev_same > 0 and EST_FROM <= hm < "1500" else None
        return {
            "date": _ymd(date), "time": f"{hm[:2]}:{hm[2:]}", "closed": hm >= "1500", "prev_date": _ymd(pdate),
            "vol": round(vol), "prev_same": round(prev_same), "prev_full": round(prev_full),
            "est_full": None if est is None else round(est),
            # 比昨天同一时刻多（正）还是少（负）百分之几；昨天那时还没成交就不比
            "diff_pct": round((vol / prev_same - 1) * 100, 1) if prev_same > 0 else None,
        }
    except Exception:
        raise QuoteError(BAD)


def add_turnover(result: dict[str, Any], shares: float) -> None:
    """有流通股本就把三个成交量换成换手率（%）；没有（ETF 等）就只留成交量的对比。"""
    for src, dst in (("vol", "turnover"), ("prev_same", "prev_same_turnover"), ("prev_full", "prev_full_turnover"), ("est_full", "est_full_turnover")):
        result[dst] = round(min(result[src] * 100 / shares * 100, 100.0), 2) if shares > 0 and result[src] is not None else None


def _shares(code: str) -> float:
    try:
        q = quotes.get_quote(code)
        price, mcap = float(q.get("price") or 0), float(q.get("free_mcap_yi") or 0)
        return mcap * 1e8 / price if price > 0 and mcap > 0 else 0.0
    except Exception:
        return 0.0


def get(code: str) -> dict[str, Any]:
    sym = quotes.symbol(code)
    if sym is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码", not_found=True)
    with _lock:
        hit = _cache.get(sym)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    try:
        text = _http_get(f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={sym}", UA, "utf-8")
    except QuoteError:
        raise
    except Exception:
        raise QuoteError("分时成交量暂时取不到")
    result = parse(text, sym)
    add_turnover(result, _shares(code))
    result.update(code=code, source_name="腾讯财经")
    with _lock:
        _cache[sym] = (time.monotonic() + (CLOSED_TTL if result["closed"] else CACHE_TTL), result)
    return result
