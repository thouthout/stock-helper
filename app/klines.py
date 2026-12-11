"""K 线（5 分钟 / 15 分钟）和当天分时。腾讯财经为主；K 线有新浪做备用，分时只有腾讯。只用标准库。

2026-11-26 在服务器上实测：
  - 腾讯 K 线   https://ifzq.gtimg.cn/appstock/app/kline/mkline?param=sz300364,m5,,320
      每根：[时间 YYYYMMDDHHMM（这根 K 线的结束时间）, 开, 收, 高, 低, 成交量(手), {}, 换手]，一次最多 320 根，够算指标。
  - 腾讯分时    https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=sz300364
      每分钟："HHMM 价格 累计成交量(手) 累计成交额(元)"。均价线（黄线）= 累计成交额 / 累计成交股数。
  - 新浪 K 线   https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData?symbol=sz300364&scale=5&datalen=320
      成交量单位是股（腾讯是手），这里统一换成手。
都没有官方限流规则；这里每只股票每个周期 5 秒缓存，加上和实时行情一样的 15 秒熔断。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable

from .quotes import BREAKER_SECONDS, QuoteError, _http_get, _num, INDEX_NAMES, symbol

log = logging.getLogger("t0journal.klines")

PERIODS = {"m5": 5, "m15": 15, "day": 0}      # day：日 K（前复权），只有腾讯一个来源
MAX_BARS = 320
CACHE_TTL = 5.0                              # K 线一根要 5/15 分钟才走完，分时一分钟一个点；5 秒缓存足够新，也不会给上游压力
UA = {"User-Agent": "Mozilla/5.0"}


def _bar(t: str, o: float, h: float, low: float, c: float, v: float) -> dict[str, Any]:
    if not (o > 0 and h > 0 and low > 0 and c > 0) or h < low:
        raise QuoteError("上游返回的 K 线数据不可用")
    return {"t": t, "o": o, "h": h, "l": low, "c": c, "v": v}


def parse_tencent_kline(text: str, code: str, period: str) -> dict[str, Any]:
    sym = symbol(code)
    try:
        node = json.loads(text)["data"][sym]
    except (ValueError, KeyError, TypeError):
        raise QuoteError("腾讯返回的 K 线格式不对")
    rows = node.get(period) if isinstance(node, dict) else None
    if not rows:
        if isinstance(node, dict) and not (node.get("qt") or {}).get(sym):
            raise QuoteError("没有找到这只股票的 K 线，请检查代码", not_found=True)
        raise QuoteError("腾讯没有返回 K 线")
    bars = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 6 or len(str(r[0])) != 12:
            raise QuoteError("腾讯返回的 K 线格式不对")
        s = str(r[0])
        t = f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}"
        bars.append(_bar(t, _num(r[1]), _num(r[3]), _num(r[4]), _num(r[2]), _num(r[5])))      # 腾讯的顺序是 开、收、高、低
    return {"code": code, "period": period, "bars": bars, "source": "tencent"}


def parse_sina_kline(text: str, code: str, period: str) -> dict[str, Any]:
    try:
        rows = json.loads(text)
    except ValueError:
        raise QuoteError("新浪返回的 K 线格式不对")
    if rows is None:
        raise QuoteError("没有找到这只股票的 K 线，请检查代码", not_found=True)
    if not isinstance(rows, list) or not rows:
        raise QuoteError("新浪没有返回 K 线")
    bars = []
    for r in rows:
        if not isinstance(r, dict) or len(str(r.get("day", ""))) < 16:
            raise QuoteError("新浪返回的 K 线格式不对")
        bars.append(_bar(str(r["day"])[:16], _num(r.get("open")), _num(r.get("high")), _num(r.get("low")), _num(r.get("close")),
                         round(_num(r.get("volume")) / 100, 2)))                                # 股 → 手
    return {"code": code, "period": period, "bars": bars, "source": "sina"}


def parse_tencent_minute(text: str, code: str) -> dict[str, Any]:
    sym = symbol(code)
    try:
        node = json.loads(text)["data"][sym]
        inner = node["data"]
        rows, day = inner["data"], str(inner["date"])
    except (ValueError, KeyError, TypeError):
        raise QuoteError("腾讯返回的分时格式不对")
    qt = (node.get("qt") or {}).get(sym) or []
    if not rows:
        if not qt:
            raise QuoteError("没有找到这只股票的分时，请检查代码", not_found=True)
        raise QuoteError("今天还没有分时数据")
    if len(day) != 8:
        raise QuoteError("腾讯返回的分时格式不对")
    is_index = code in INDEX_NAMES                                         # 指数没有"成交均价"（成交额 ÷ 成交量得不到点位），均价线改用今天到这一分钟为止的平均点位
    pts, prev_v, prev_a, p_sum = [], 0.0, 0.0, 0.0
    for line in rows:
        f = str(line).split(" ")
        if len(f) < (3 if is_index else 4) or len(f[0]) != 4:              # 北证50 的分时没有成交额那一列
            raise QuoteError("腾讯返回的分时格式不对")
        p, cv, ca = _num(f[1]), _num(f[2]), _num(f[3]) if len(f) > 3 else 0.0
        if p <= 0:
            continue
        if f[0] > "1500":                                                  # 创业板、科创板 15:05~15:30 有盘后固定价格交易，腾讯会把这些点也放进分时；
            continue                                                       # 它们成交量极小、价格不动，不是盘中走势，画进图里还会被当成"缩量"误标成信号
        pts.append({
            "t": f"{f[0][:2]}:{f[0][2:]}", "p": p,
            "v": max(cv - prev_v, 0.0),                                    # 这一分钟的成交量（手）
            "avg": round((p_sum + p) / (len(pts) + 1), 4) if is_index else round(ca / (cv * 100), 4) if cv > 0 else p,     # 均价线：累计成交额 / 累计成交股数
        })
        p_sum += p
        prev_v, prev_a = cv, ca
    if not pts:
        raise QuoteError("今天还没有分时数据")
    return {"code": code, "date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "prev_close": _num(qt[4]) if len(qt) > 4 else None,
            "points": pts, "source": "tencent", "is_index": is_index}


def fetch_tencent_kline(code: str, period: str) -> dict[str, Any]:
    url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={symbol(code)},{period},,{MAX_BARS}"
    return parse_tencent_kline(_http_get(url, UA, "utf-8"), code, period)


def parse_tencent_day(text: str, code: str) -> dict[str, Any]:
    """日 K：web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sz300364,day,,,320,qfq，每行 日期、开、收、高、低、成交量(手)。
    股票的前复权数据在 qfqday 里；指数、ETF 没有复权，只有 day。停牌那天没有成交，上游本来就不给。"""
    sym = symbol(code)
    try:
        node = json.loads(text)["data"][sym]
        rows = node.get("qfqday") or node.get("day")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise QuoteError("腾讯返回的日 K 线格式不对")
    if not rows:
        if not (node.get("qt") or {}).get(sym):
            raise QuoteError("没有找到这只股票的 K 线，请检查代码", not_found=True)
        raise QuoteError("腾讯没有返回日 K 线")
    bars = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 6 or len(str(r[0])) != 10:
            raise QuoteError("腾讯返回的日 K 线格式不对")
        bars.append(_bar(str(r[0]), _num(r[1]), _num(r[3]), _num(r[4]), _num(r[2]), _num(r[5])))      # 顺序是 开、收、高、低
    return {"code": code, "period": "day", "bars": bars, "source": "tencent", "adjusted": bool(node.get("qfqday"))}


# 日 K 的三个地址，给的是同一份数据。web.ifzq 那个出过整条路径拒绝访问（501）的情况，所以留两个备用的
DAY_URLS = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{n},qfq",
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{n},qfq",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{n},qfq",      # 每行后面多几列（换手率、成交额），解析时只用前 6 列
)


def fetch_tencent_day(code: str, period: str = "day", which: int = 0) -> dict[str, Any]:
    return parse_tencent_day(_http_get(DAY_URLS[which].format(sym=symbol(code), n=MAX_BARS), UA, "utf-8"), code)


def fetch_tencent_day_b(code: str, period: str = "day") -> dict[str, Any]:
    return fetch_tencent_day(code, period, 1)


def fetch_tencent_day_c(code: str, period: str = "day") -> dict[str, Any]:
    return fetch_tencent_day(code, period, 2)


def fetch_sina_kline(code: str, period: str) -> dict[str, Any]:
    url = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
           f"?symbol={symbol(code)}&scale={PERIODS[period]}&ma=no&datalen={MAX_BARS}")
    return parse_sina_kline(_http_get(url, {"Referer": "https://finance.sina.com.cn", **UA}, "utf-8"), code, period)


def fetch_tencent_minute(code: str, period: str = "") -> dict[str, Any]:
    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={symbol(code)}"
    return parse_tencent_minute(_http_get(url, UA, "utf-8"), code)


_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_down_until: dict[str, float] = {}
_lock = threading.Lock()


def _get(key: str, code: str, period: str, sources: tuple[tuple[str, Callable[[str, str], dict[str, Any]]], ...]) -> dict[str, Any]:
    if symbol(code) is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码")
    mono = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > mono:
            return hit[1]
        usable = [s for s in sources if _down_until.get(s[0], 0) <= mono]
    errors: list[str] = []
    result = None
    for name, fn in (usable or list(sources)):
        try:
            result = fn(code, period)
            with _lock:
                _down_until.pop(name, None)
            break
        except QuoteError as e:
            if e.not_found:
                raise
            errors.append(f"{name}：{e}")
            with _lock:
                _down_until[name] = time.monotonic() + BREAKER_SECONDS
        except Exception as e:
            errors.append(f"{name}：{type(e).__name__}")
            log.warning("K 线源 %s 失败 key=%s: %r", name, key, e)
            with _lock:
                _down_until[name] = time.monotonic() + BREAKER_SECONDS
    if result is None:
        raise QuoteError("暂时取不到数据（" + "；".join(errors) + "）")
    with _lock:
        if len(_cache) > 500:
            for k in [k for k, v in _cache.items() if v[0] <= mono]:
                _cache.pop(k, None)
        _cache[key] = (mono + CACHE_TTL, result)
    return result


def get_kline(code: str, period: str) -> dict[str, Any]:
    if period not in PERIODS:
        raise QuoteError("周期只支持 m5（5 分钟）、m15（15 分钟）和 day（日 K）")
    if period == "day":
        return _get(f"k:day:{code}", code, period, (("腾讯日K", fetch_tencent_day), ("腾讯日K备用", fetch_tencent_day_b), ("腾讯日K备用2", fetch_tencent_day_c)))
    return _get(f"k:{period}:{code}", code, period, (("腾讯K线", fetch_tencent_kline), ("新浪K线", fetch_sina_kline)))


def get_minute(code: str) -> dict[str, Any]:
    return _get(f"m:{code}", code, "", (("腾讯分时", fetch_tencent_minute),))
