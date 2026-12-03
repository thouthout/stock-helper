"""大盘成交额：今天到现在沪深两市成交了多少、比昨天同一时刻多还是少（放量 / 缩量）、按比例估的全天成交额，以及涨跌家数。

数据来自腾讯财经的公开接口：
  成交额  web.ifzq.gtimg.cn/appstock/app/day/query?code=sh000001   最近 5 个交易日的分时，每行 "HHMM 价格 累计量 累计成交额"
  涨跌家数 qt.gtimg.cn/q=bkqtRank_A_sh,bkqtRank_A_sz               第 3~5 项 = 涨 / 平 / 跌
涨停 / 跌停家数来自东方财富的"涨跌分布"（腾讯没有这两个数）：
  push2ex.eastmoney.com/getTopicZDFenBu     fenbu 里 "11" 这一档 = 涨停家数，"-11" = 跌停家数（东财的口径，可能和别的软件差几家）
口径：沪市 = 上证指数，深市 = 深证成指的成交额相加；北交所的分时这个接口取不到，没有算进去（一天几十亿，不影响放量缩量的判断）。
"估全天" = 昨天全天 × 今天到现在 ÷ 昨天同一时刻，只是按比例外推，不是预测；开盘头几分钟比例不稳，不给。
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any

from .quotes import QuoteError, _http_get

UA = {"User-Agent": "Mozilla/5.0"}
INDEXES = ("sh000001", "sz399001")
CACHE_TTL = 15.0                 # 秒：成交额一分钟才更新一次
CLOSED_TTL = 120.0               # 收盘后数字不再变
# 上证指数 深证成指 创业板指 科创50 北证50 / 沪深300 上证50 中证500 中证1000。九个指数拼在一个请求里一次取回
IDX = ("sh000001", "sz399001", "sz399006", "sh000688", "bj899050", "sh000300", "sh000016", "sh000905", "sh000852")
EST_FROM = "0935"                # 这个时间之前不估全天

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _rows(day: dict[str, Any]) -> list[tuple[str, float]]:
    out = []
    for line in day.get("data") or []:
        p = str(line).split()
        if len(p) < 4 or len(p[0]) != 4 or not p[0].isdigit() or p[0] > "1500":
            continue
        amt = float(p[3])
        if amt < 0:
            raise ValueError("negative amount")
        out.append((p[0], amt))
    return out


def parse_days(text: str, sym: str) -> dict[str, Any]:
    """一个指数：今天到现在的累计成交额、昨天同一时刻的、昨天全天的。"""
    try:
        days = json.loads(text)["data"][sym]["data"]
        today, prev = days[0], days[1]
        t, y = _rows(today), _rows(prev)
        date = str(today["date"])
        if not t or not y or len(date) != 8 or not date.isdigit():
            raise ValueError("empty")
        hm, amt = t[-1]
        same = [a for h, a in y if h <= hm]
        return {"date": date, "hm": hm, "amount": amt, "prev_same": same[-1] if same else 0.0, "prev_full": y[-1][1]}
    except QuoteError:
        raise
    except Exception:
        raise QuoteError("大盘成交额的数据格式不对，暂时取不到")


def parse_breadth(text: str) -> dict[str, int] | None:
    """涨跌家数（沪深合计）。这一项取不到就不显示，不影响成交额。"""
    try:
        up = flat = down = 0
        n = 0
        for part in text.split(";"):
            if '="' not in part:
                continue
            f = part.split('="', 1)[1].rstrip('"').split("~")
            u, fl, d = int(f[2]), int(f[3]), int(f[4])
            if min(u, fl, d) < 0:
                return None
            up, flat, down, n = up + u, flat + fl, down + d, n + 1
        return {"up": up, "flat": flat, "down": down} if n == 2 else None
    except Exception:
        return None


def parse_indexes(text: str) -> list[dict[str, Any]]:
    """几个指数的点位和涨跌（qt.gtimg.cn：第 2 项名称、第 4 项现价、第 32 项涨跌点数、第 33 项涨跌幅 %）。哪个解析不了就跳过哪个。"""
    out = []
    for part in text.split(";"):
        if '="' not in part:
            continue
        try:
            f = part.split('="', 1)[1].split("~")
            name, price, chg, pct = f[1].strip(), float(f[3]), float(f[31]), float(f[32])
            if not name or len(name) > 12 or price <= 0 or abs(pct) > 40:
                continue
            sym = part.split('="', 1)[0].strip().rsplit("v_", 1)[-1]
            out.append({"name": name, "code": f[2], "sym": sym if sym in IDX else None, "price": price, "chg": chg, "pct": pct})
        except Exception:
            continue
    return out


EM_FENBU = "https://push2ex.eastmoney.com/getTopicZDFenBu?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt"


def parse_limits(text: str, date: str) -> dict[str, int] | None:
    """涨停 / 跌停家数。date 是成交额那边的交易日（YYYYMMDD）：东财给的不是同一天就不要，免得把昨天的数当成今天的。"""
    try:
        d = json.loads(text)["data"]
        if str(d["qdate"]) != date:
            return None
        m: dict[str, int] = {}
        for item in d["fenbu"]:
            for k, v in item.items():
                m[str(k)] = int(v)
        up, down = m["11"], m["-11"]
        return {"up": up, "down": down} if up >= 0 and down >= 0 else None
    except Exception:
        return None


def _limits_text() -> str | None:
    try:
        return _http_get(EM_FENBU, {"Referer": "https://quote.eastmoney.com/ztb/", **UA}, "utf-8")
    except Exception:
        return None


def _indexes() -> list[dict[str, Any]]:
    try:
        return parse_indexes(_http_get("https://qt.gtimg.cn/q=" + ",".join(IDX), UA, "gbk"))
    except Exception:
        return []


def build(parts: list[dict[str, Any]], breadth: dict[str, int] | None, indexes: list[dict[str, Any]] | None = None,
          limits_text: str | None = None) -> dict[str, Any]:
    if len({p["date"] for p in parts}) != 1:
        raise QuoteError("沪深两市的数据不是同一天的，稍后再试")
    hm = min(p["hm"] for p in parts)
    amount = sum(p["amount"] for p in parts)
    prev_same = sum(p["prev_same"] for p in parts)
    prev_full = sum(p["prev_full"] for p in parts)
    closed = hm >= "1500"
    est: float | None
    if closed:
        est = amount
    elif hm >= EST_FROM and prev_same > 0:
        est = prev_full * amount / prev_same
    else:
        est = None
    d = parts[0]["date"]
    return {
        "date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "time": f"{hm[:2]}:{hm[2:]}", "closed": closed,
        "amount": round(amount), "prev_same": round(prev_same), "prev_full": round(prev_full),
        "diff": round(amount - prev_same) if prev_same > 0 else None,
        "est_full": None if est is None else round(est),
        "est_diff": None if est is None else round(est - prev_full),
        "breadth": breadth, "indexes": indexes or [], "source": "tencent",
        "limits": parse_limits(limits_text, d) if limits_text else None,
    }


def _breadth() -> dict[str, int] | None:
    try:
        return parse_breadth(_http_get("https://qt.gtimg.cn/q=bkqtRank_A_sh,bkqtRank_A_sz", UA, "gbk"))
    except Exception:
        return None


def fetch() -> dict[str, Any]:
    """几个请求同时发：一个个等的话，没缓存时要 3 秒多。"""
    with ThreadPoolExecutor(max_workers=5) as ex:
        days = [ex.submit(lambda s=s: parse_days(_http_get(f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={s}", UA, "utf-8"), s)) for s in INDEXES]
        breadth = ex.submit(_breadth)
        indexes = ex.submit(_indexes)
        limits = ex.submit(_limits_text)
        return build([d.result() for d in days], breadth.result(), indexes.result(), limits.result())


def get_market() -> dict[str, Any]:
    with _lock:
        mono = time.monotonic()
        hit = _cache.get("m")
        if hit and hit[0] > mono:
            return hit[1]
        try:
            result = fetch()
        except QuoteError:
            raise
        except Exception:
            raise QuoteError("大盘成交额暂时取不到")
        _cache["m"] = (time.monotonic() + (CLOSED_TTL if result["closed"] else CACHE_TTL), result)
        return result
