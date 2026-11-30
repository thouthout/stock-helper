"""龙虎榜：一只股票最近上了几次榜、买卖前五的营业部各是谁、机构和北向各净买了多少，并给营业部标上「市场俗称」。只用标准库。

数据来自东方财富数据中心的公开接口（交易所每天收盘后公布龙虎榜，这里是它的整理版）：
    https://datacenter-web.eastmoney.com/api/data/v1/get
      reportName=RPT_DAILYBILLBOARD_DETAILSNEW     某只股票的上榜记录
      reportName=RPT_BILLBOARD_DAILYDETAILSBUY     某天买入金额最大的前 5 个营业部
      reportName=RPT_BILLBOARD_DAILYDETAILSSELL    某天卖出金额最大的前 5 个营业部

营业部的「市场俗称」来自 app/data/youzi_seats.json（出处和局限写在那个文件里）：只是市场上流传的说法，
同一个营业部里有很多客户，上榜的不一定是传闻里的那个人。所以这里只做标注，不下"谁在买"的结论，更不据此判断涨跌。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .quotes import QuoteError, _http_get, market_prefix

API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
CACHE_TTL = 600.0                # 秒：龙虎榜一天只在收盘后更新一次
MAX_RECORDS = 8                  # 最多列最近几次上榜
FALLBACK_MAX_MCAP = 50_000_000_000      # 没写市值上限的，按 500 亿算（原表的做法：短线资金一般不碰超大盘）

_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _load_seats() -> tuple[dict[str, dict[str, Any]], str]:
    doc = json.loads((Path(__file__).parent / "data" / "youzi_seats.json").read_text(encoding="utf-8"))
    by_seat: dict[str, dict[str, Any]] = {}
    for p in doc.get("seats", []):
        for s in p.get("seats", []):
            by_seat[s] = p
    return by_seat, str(doc.get("_as_of") or "")


SEAT_OWNER, SEATS_AS_OF = _load_seats()


def _get(report: str, flt: str, size: int, sort: str) -> list[dict[str, Any]]:
    q = {"reportName": report, "columns": "ALL", "pageNumber": "1", "pageSize": str(size), "sortColumns": sort, "sortTypes": "-1",
         "source": "WEB", "client": "WEB", "filter": flt}
    key = report + "|" + flt
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    try:
        d = json.loads(_http_get(API + "?" + urllib.parse.urlencode(q), HEADERS, "utf-8"))
        rows = (d.get("result") or {}).get("data") or []          # 没上过榜时 result 是 null
        if not isinstance(rows, list):
            raise ValueError("bad shape")
    except Exception:
        raise QuoteError("龙虎榜数据暂时取不到，请稍后再试")
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        _cache[key] = (time.monotonic() + CACHE_TTL, rows)
    return rows


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _wan(v: Any) -> float | None:
    x = _f(v)
    return None if x is None else round(x / 1e4, 1)


def seat_kind(name: str) -> str:
    """营业部属于哪一类：机构专用 / 沪深股通（北向资金）/ 普通营业部。这是交易所公布的名称本身就能看出来的，不是推测。"""
    if "机构专用" in name:
        return "机构专用"
    if "股通专用" in name or "港股通" in name:
        return "沪深股通"
    return "营业部"


def tag_seat(name: str, free_mcap: float | None) -> dict[str, Any] | None:
    """营业部名称完全对上表里的席位，才标注市场俗称；顺带说这只票的流通市值在不在表里写的常见范围内。"""
    p = SEAT_OWNER.get(name.strip())
    if not p:
        return None
    lo, hi = p.get("min_mcap"), p.get("max_mcap") or (None if p.get("min_mcap") else FALLBACK_MAX_MCAP)
    fit = None
    if free_mcap:
        fit = not ((lo and free_mcap < lo) or (hi and free_mcap > hi))
    return {"market_nickname": p["nickname"], "said_style": p["style"], "mcap_in_usual_range": fit}


def _seat_rows(rows: list[dict[str, Any]], free_mcap: float | None) -> list[dict[str, Any]]:
    out, seen = [], set()
    for r in rows:
        name = str(r.get("OPERATEDEPT_NAME") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        it: dict[str, Any] = {"seat": name, "kind": seat_kind(name), "buy_wan": _wan(r.get("BUY")), "sell_wan": _wan(r.get("SELL")), "net_wan": _wan(r.get("NET"))}
        tag = tag_seat(name, free_mcap)
        if tag:
            it.update(tag)
        out.append(it)
    return out


def get_lhb(code: str, day: str | None = None) -> dict[str, Any]:
    """一只股票的龙虎榜：最近的上榜记录 + 其中一天（默认最近一次）的买卖前五营业部。"""
    if market_prefix(code) is None:
        raise QuoteError("只支持 6 位数字的 A 股代码")
    hist = _get("RPT_DAILYBILLBOARD_DETAILSNEW", f'(SECURITY_CODE="{code}")', 30, "TRADE_DATE")
    if not hist:
        return {"code": code, "on_list": False, "note": "这只股票没有查到龙虎榜上榜记录。"}
    records, seen = [], set()
    for r in hist:
        d = str(r.get("TRADE_DATE") or "")[:10]
        key = (d, r.get("EXPLANATION"))
        if not d or key in seen:
            continue
        seen.add(key)
        records.append({"date": d, "reason": str(r.get("EXPLANATION") or "")[:60], "close": _f(r.get("CLOSE_PRICE")),
                        "change_pct": None if _f(r.get("CHANGE_RATE")) is None else round(_f(r.get("CHANGE_RATE")), 2),      # type: ignore[arg-type]
                        "turnover_pct": None if _f(r.get("TURNOVERRATE")) is None else round(_f(r.get("TURNOVERRATE")), 2),  # type: ignore[arg-type]
                        "list_net_buy_wan": _wan(r.get("BILLBOARD_NET_AMT")),
                        "next_day_change_pct": None if _f(r.get("D1_CLOSE_ADJCHRATE")) is None else round(_f(r.get("D1_CLOSE_ADJCHRATE")), 2)})  # type: ignore[arg-type]
    records = records[:MAX_RECORDS]
    dates = sorted({r["date"] for r in records}, reverse=True)
    pick = day if day in dates else dates[0]
    src = next(r for r in hist if str(r.get("TRADE_DATE") or "")[:10] == pick)
    free_mcap = _f(src.get("FREE_MARKET_CAP"))
    flt = f"(TRADE_DATE='{pick}')(SECURITY_CODE=\"{code}\")"
    buy = _seat_rows(_get("RPT_BILLBOARD_DAILYDETAILSBUY", flt, 10, "BUY"), free_mcap)[:5]
    sell = _seat_rows(_get("RPT_BILLBOARD_DAILYDETAILSSELL", flt, 10, "SELL"), free_mcap)[:5]
    both = {s["seat"]: s for s in buy + sell}.values()
    net = lambda kind: round(sum((s["net_wan"] or 0) for s in both if s["kind"] == kind), 1)       # noqa: E731
    tagged = [{"seat": s["seat"], "market_nickname": s["market_nickname"], "said_style": s["said_style"], "net_wan": s["net_wan"],
               "mcap_in_usual_range": s["mcap_in_usual_range"]} for s in both if s.get("market_nickname")]
    return {
        "code": code, "name": str(src.get("SECURITY_NAME_ABBR") or "").replace(" ", ""), "on_list": True,
        "recent_records": records, "count_in_recent_records": len(dates),
        "detail_date": pick, "free_market_cap_yi": None if not free_mcap else round(free_mcap / 1e8, 1),
        "top_buy_seats": buy, "top_sell_seats": sell,
        "institution_net_wan": net("机构专用"), "stock_connect_net_wan": net("沪深股通"),
        "seats_with_market_nickname": tagged,
        "note": "金额单位万元，净额 = 买入 − 卖出，只统计上榜的前五营业部，不是全天全部成交。"
                "market_nickname / said_style 是市场上流传的营业部俗称和风格说法（资料截至 " + SEATS_AS_OF + "），没有官方依据，"
                "同一营业部有很多客户，上榜的不一定是传闻里的人——引用时必须说明这是市场流传的说法。"
                "next_day_change_pct 是那次上榜后下一个交易日的涨跌幅，属于已经发生的事实，不代表这次会怎样。"
                "这些都只是已公布的事实，不是买卖信号。",
    }
