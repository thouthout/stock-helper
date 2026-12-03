"""股东情况：股东户数（和往期的变化）、机构持股占流通股的比例（按机构类型）、十大流通股东。只用标准库。

数据来自东方财富数据中心的公开报表（和龙虎榜是同一个接口），都是上市公司定期报告里披露的数，一个季度更新一次：
    RPT_HOLDERNUM_DET        股东户数：每期的户数、较上期变化、户均持股、户均市值
    RPT_MAIN_ORGHOLD         机构持股：每个报告期按机构类型（基金、社保、QFII、保险、券商、信托、其他）汇总，ORG_TYPE=00 是合计
    RPT_F10_EH_FREEHOLDERS   十大流通股东

要注意的三点（页面和 AI 助手都要照着说，不能说过头）：
  1. 没有「散户占比」这个公开数据。能算的只是：100% − 机构合计 − 十大流通股东里的个人 = 其余股东，
     这里面既有散户，也有没进前十、又不必披露的机构和大户，所以只能叫「其余」，不能叫散户。
  2. 一季报、三季报里基金只披露前十大重仓股，机构家数和占比会比半年报、年报明显偏少，相邻两期不能直接比。
  3. 都是报告期末那一天的数，公告还要晚一两个月，不代表现在。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from typing import Any

from .quotes import QuoteError, _http_get, market_prefix

API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
CACHE_TTL = 6 * 3600.0           # 一个季度才更新一次
SOURCE_NAME = "东方财富"
HISTORY = 8                      # 股东户数往回看几期
SUFFIX = {"sh": "SH", "sz": "SZ", "bj": "BJ"}

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _rows(report: str, flt: str, size: int, sort: str) -> list[dict[str, Any]]:
    q = {"reportName": report, "columns": "ALL", "pageNumber": "1", "pageSize": str(size), "sortColumns": sort, "sortTypes": "-1",
         "source": "WEB", "client": "WEB", "filter": flt}
    d = json.loads(_http_get(API + "?" + urllib.parse.urlencode(q), HEADERS, "utf-8"))
    rows = (d.get("result") or {}).get("data") or []              # 没有数据时 result 是 null
    if not isinstance(rows, list):
        raise ValueError("bad shape")
    return [r for r in rows if isinstance(r, dict)]


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _d(v: Any) -> str:
    return str(v or "")[:10]


def build_count(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    hist = []
    for r in rows:
        n, day = _f(r.get("HOLDER_NUM")), _d(r.get("END_DATE"))
        if n is None or n <= 0 or len(day) != 10:
            continue
        hist.append({"date": day, "holders": int(n), "change": _f(r.get("HOLDER_NUM_CHANGE")), "change_pct": _f(r.get("HOLDER_NUM_RATIO")),
                     "avg_shares": _f(r.get("AVG_HOLD_NUM")), "avg_value": _f(r.get("AVG_MARKET_CAP")), "price_change_pct": _f(r.get("INTERVAL_CHRATE")),
                     "notice_date": _d(r.get("HOLD_NOTICE_DATE")) or None})
    if not hist:
        return None
    hist.sort(key=lambda x: x["date"])
    seen: dict[str, dict[str, Any]] = {x["date"]: x for x in hist}        # 同一天有重复行时留后面那条
    hist = list(seen.values())[-HISTORY:]
    return {"latest": hist[-1], "history": [{k: x[k] for k in ("date", "holders", "change_pct")} for x in hist]}


def build_inst(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    by_day: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        day = _d(r.get("REPORT_DATE"))
        if len(day) == 10:
            by_day.setdefault(day, []).append(r)
    periods = []
    for day in sorted(by_day):
        total = next((r for r in by_day[day] if str(r.get("ORG_TYPE")) == "00"), None)
        ratio = _f(total.get("FREESHARES_RATIO")) if total else None
        if ratio is None:
            continue
        types = [{"name": str(r.get("ORG_TYPE_NAME") or "其他"), "count": int(_f(r.get("HOULD_NUM")) or 0), "free_ratio": round(_f(r.get("FREESHARES_RATIO")) or 0.0, 2),
                  "change": str(r.get("HOLDCHA") or "") or None}
                 for r in by_day[day] if str(r.get("ORG_TYPE")) != "00" and (_f(r.get("FREESHARES_RATIO")) or 0) > 0]
        types.sort(key=lambda t: -t["free_ratio"])
        periods.append({"date": day, "free_ratio": round(ratio, 2), "count": int(_f(total.get("HOULD_NUM")) or 0), "types": types,
                        "partial": day[5:7] in ("03", "09")})          # 一、三季报：基金只披露前十大重仓，数会偏少
    if not periods:
        return None
    return {"latest": periods[-1], "history": [{k: p[k] for k in ("date", "free_ratio", "count", "partial")} for p in periods[-4:]]}


def build_top10(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    days = [_d(r.get("END_DATE")) for r in rows if len(_d(r.get("END_DATE"))) == 10]
    if not days:
        return None
    day, out = max(days), []
    for r in rows:
        ratio = _f(r.get("FREE_HOLDNUM_RATIO"))
        if _d(r.get("END_DATE")) != day or ratio is None or ratio <= 0:
            continue
        out.append({"rank": int(_f(r.get("HOLDER_RANK")) or 0), "name": str(r.get("HOLDER_NAME") or "")[:60], "type": str(r.get("HOLDER_TYPE") or "") or None,
                    "is_org": str(r.get("IS_HOLDORG")) == "1", "free_ratio": round(ratio, 2), "change": str(r.get("HOLD_NUM_CHANGE") or "") or None})
    if not out:
        return None
    out.sort(key=lambda x: x["rank"] or 99)
    out = out[:10]
    return {"date": day, "rows": out, "sum_ratio": round(sum(x["free_ratio"] for x in out), 2),
            "person_ratio": round(sum(x["free_ratio"] for x in out if not x["is_org"]), 2)}


def get(code: str) -> dict[str, Any]:
    pre = market_prefix(code)
    if pre is None:
        raise QuoteError("只支持 6 位数字的 A 股代码")
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    parts: dict[str, Any] = {}
    failed = 0
    for key, fn, args in (("count", build_count, ("RPT_HOLDERNUM_DET", f'(SECURITY_CODE="{code}")', 12, "END_DATE")),
                          ("inst", build_inst, ("RPT_MAIN_ORGHOLD", f'(SECURITY_CODE="{code}")', 48, "REPORT_DATE")),
                          ("top10", build_top10, ("RPT_F10_EH_FREEHOLDERS", f'(SECUCODE="{code}.{SUFFIX[pre]}")', 20, "END_DATE"))):
        try:
            parts[key] = fn(_rows(*args))
        except Exception:
            parts[key], failed = None, failed + 1
    if failed == 3:
        raise QuoteError("股东数据暂时取不到，请稍后再试")
    if not any(parts.values()):
        raise QuoteError("没有查到这只股票的股东数据（ETF、新股可能没有）", not_found=True)
    rest = None
    inst, top = parts["inst"], parts["top10"]
    if inst and top and inst["latest"]["date"] == top["date"]:            # 同一个报告期才能相减
        rest = round(max(100.0 - inst["latest"]["free_ratio"] - top["person_ratio"], 0.0), 2)
    out = {"code": code, **parts, "rest_ratio": rest, "source_name": SOURCE_NAME}
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        if not failed:                                                    # 有一段没取到就不缓存，下次再试
            _cache[code] = (time.monotonic() + CACHE_TTL, out)
    return out
