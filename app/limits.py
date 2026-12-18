"""今天的涨停 / 跌停股票列表（东方财富的涨停池、跌停池）。

  push2ex.eastmoney.com/getTopicZTPool   涨停池：连板数、首次 / 最后封板时间、炸板次数、封单资金、所属行业
  push2ex.eastmoney.com/getTopicDTPool   跌停池：连续跌停天数、最后封板时间、开板次数、封单资金
这两个接口必须带交易日（date=YYYYMMDD），先问"涨跌分布"拿到最近一个交易日。
东财的池子偶尔会随机少给几行（返回的行数比它自己报的总数 tc 少）：少了就再取，最多三次，取并集。
口径是东财的：只算当前封着板的，和别的软件可能差几家。只是列表，不是买卖建议。"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from .market import EM_FENBU
from .quotes import QuoteError, _http_get

HEADERS = {"Referer": "https://quote.eastmoney.com/ztb/", "User-Agent": "Mozilla/5.0"}
POOL = "https://push2ex.eastmoney.com/{name}?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=500&sort={sort}&date={date}"
KINDS = {"up": ("getTopicZTPool", "fbt:asc"), "down": ("getTopicDTPool", "fund:asc")}
TRIES = 3
CACHE_TTL = 20.0                 # 秒：盘中封板、开板变得快，但也不用每次打开都去问
CLOSED_TTL = 300.0               # 收盘后不再变
DATE_TTL = 600.0

_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _hms(v: Any) -> str | None:
    """93005 → 09:30:05。"""
    try:
        s = f"{int(v):06d}"
    except (TypeError, ValueError):
        return None
    return f"{s[:2]}:{s[2:4]}:{s[4:]}" if int(s) > 0 else None


def _yi(v: Any) -> float | None:
    try:
        return round(float(v) / 1e8, 2)
    except (TypeError, ValueError):
        return None


def _row(r: dict[str, Any], kind: str) -> dict[str, Any] | None:
    try:
        code, price = str(r["c"]), float(r["p"]) / 1000
        if len(code) != 6 or not code.isdigit() or price <= 0:
            return None
        out: dict[str, Any] = {
            "code": code, "name": str(r.get("n") or ""), "price": round(price, 3), "pct": round(float(r["zdp"]), 2),
            "amount_yi": _yi(r.get("amount")), "float_mcap_yi": _yi(r.get("ltsz")),
            "turnover": None if r.get("hs") is None else round(float(r["hs"]), 2),
            "seal_yi": _yi(r.get("fund")), "last_time": _hms(r.get("lbt")), "industry": str(r.get("hybk") or ""),
        }
        if kind == "up":
            tj = r.get("zttj") or {}
            out.update(boards=int(r.get("lbc") or 1), first_time=_hms(r.get("fbt")), opens=int(r.get("zbc") or 0),
                       stat=f"{int(tj['days'])} 天 {int(tj['ct'])} 板" if tj.get("days") and tj.get("ct") else None)
        else:
            out.update(boards=int(r.get("days") or 1), first_time=None, opens=int(r.get("oc") or 0), stat=None)
        return out
    except (KeyError, TypeError, ValueError):
        return None


def parse_pool(text: str, kind: str) -> tuple[list[dict[str, Any]], int, str]:
    """→ (行, 东财自己报的总数, 交易日 YYYYMMDD)。格式不对抛 QuoteError。"""
    try:
        d = json.loads(text)["data"]
        if d is None:
            return [], 0, ""
        rows = [x for x in (_row(r, kind) for r in d["pool"]) if x]
        return rows, int(d.get("tc") or len(rows)), str(d.get("qdate") or "")
    except (KeyError, TypeError, ValueError):
        raise QuoteError("涨停 / 跌停列表的格式不对，暂时看不了")


def trade_date() -> str:
    """最近一个交易日（YYYYMMDD），从东财"涨跌分布"里拿。"""
    with _lock:
        hit = _cache.get("date")
        if hit and hit[0] > time.monotonic():
            return hit[1]
    try:
        date = str(json.loads(_http_get(EM_FENBU, HEADERS, "utf-8"))["data"]["qdate"])
        if len(date) != 8 or not date.isdigit():
            raise ValueError(date)
    except Exception:
        raise QuoteError("涨停 / 跌停列表暂时取不到")
    with _lock:
        _cache["date"] = (time.monotonic() + DATE_TTL, date)
    return date


def fetch(kind: str) -> dict[str, Any]:
    name, sort = KINDS[kind]
    date = trade_date()
    seen: dict[str, dict[str, Any]] = {}
    total = 0
    for _ in range(TRIES):
        try:
            rows, total, _ = parse_pool(_http_get(POOL.format(name=name, sort=sort, date=date), HEADERS, "utf-8"), kind)
        except QuoteError:
            raise
        except Exception:
            if seen:
                break
            raise QuoteError("涨停 / 跌停列表暂时取不到")
        for r in rows:
            seen[r["code"]] = r
        if len(seen) >= total:
            break
    items = list(seen.values())
    if kind == "up":
        items.sort(key=lambda x: (-x["boards"], x["first_time"] or "99"))          # 连板多的在前，同样板数的先封板的在前
    else:
        items.sort(key=lambda x: (-x["boards"], -(x["seal_yi"] or 0)))
    return {"kind": kind, "date": f"{date[:4]}-{date[4:6]}-{date[6:]}", "total": max(total, len(items)), "items": items,
            "missing": max(total - len(items), 0)}


def get(kind: str) -> dict[str, Any]:
    if kind not in KINDS:
        raise QuoteError("只有 up（涨停）和 down（跌停）两种")
    with _lock:
        hit = _cache.get(kind)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    result = fetch(kind)
    now = time.localtime()
    closed = time.strftime("%Y-%m-%d", now) != result["date"] or (now.tm_hour, now.tm_min) >= (15, 5)
    with _lock:
        _cache[kind] = (time.monotonic() + (CLOSED_TTL if closed else CACHE_TTL), result)
    return result
