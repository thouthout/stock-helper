"""按代码 / 名称 / 拼音首字母搜股票，给「股票管理」添加股票时用：只能从搜到的结果里选，不能手填。只用标准库。

2026-11-26 在服务器上实测腾讯的搜索提示接口：
    https://smartbox.gtimg.cn/s3/?v=2&q=兴森&t=all
    → v_hint="sz~002436~\\u5174\\u68ee\\u79d1\\u6280~xskj~GP-A^sh~603011~...~GP-A"      （没有结果是 v_hint="N"）
  每条：市场~代码~名称（\\uXXXX 转义）~拼音首字母~类型；q 可以是代码的一部分、名称、拼音首字母。
  结果里还会有港股、美股、基金，这里只留本应用取得到行情的：6 位数字、市场和代码段对得上的 A 股 / ETF。
"""
from __future__ import annotations

import re
import threading
import time
import urllib.parse
from typing import Any

from . import quotes
from .quotes import QuoteError, market_prefix

MAX_RESULTS = 10
CACHE_TTL = 60.0                             # 同一个关键词一分钟内不重复问上游
MARKET_NAME = {"sh": "沪市", "sz": "深市", "bj": "北交所"}
QUERY_RE = re.compile(r"^[0-9A-Za-z一-鿿㐀-䶿*]{1,20}$")     # 数字、字母、汉字（*ST 的星号）；别的字符一律不往上游送
_ESC = re.compile(r"\\u([0-9a-fA-F]{4})")

_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()


def normalize(q: str) -> str | None:
    q = re.sub(r"\s+", "", q or "")
    return q if QUERY_RE.match(q) else None


def parse_tencent_hint(text: str) -> list[dict[str, Any]]:
    m = re.search(r'v_hint="([^"]*)"', text)
    if not m:
        raise QuoteError("腾讯返回的搜索结果格式不对")
    body = m.group(1)
    if body in ("", "N"):
        return []
    out, seen = [], set()
    for item in body.split("^"):
        f = item.split("~")
        if len(f) < 3:
            continue
        market, code = f[0].lower(), f[1]
        name = _ESC.sub(lambda g: chr(int(g.group(1), 16)), f[2]).strip()
        if market_prefix(code) != market or not name or code in seen:          # 港股、美股、场外基金等：取不到行情，不给选
            continue
        seen.add(code)
        out.append({"code": code, "name": name[:50], "market": MARKET_NAME.get(market, market)})
        if len(out) >= MAX_RESULTS:
            break
    return out


def search(q: str) -> list[dict[str, Any]]:
    key = normalize(q)
    if key is None:
        raise QuoteError("搜索词只能是数字、字母或汉字（最多 20 个字符）")
    mono = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > mono:
            return hit[1]
    url = "https://smartbox.gtimg.cn/s3/?v=2&t=all&q=" + urllib.parse.quote(key)
    try:
        result = parse_tencent_hint(quotes._http_get(url, {"User-Agent": "Mozilla/5.0"}, "utf-8"))
    except QuoteError:
        raise
    except Exception as e:
        raise QuoteError(f"搜索接口暂时不通（{type(e).__name__}）")
    with _lock:
        if len(_cache) > 500:
            for k in [k for k, v in _cache.items() if v[0] <= mono]:
                _cache.pop(k, None)
        _cache[key] = (mono + CACHE_TTL, result)
    return result
