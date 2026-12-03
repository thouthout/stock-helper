"""实时行情：腾讯财经为主，新浪财经备用。只用标准库，不加依赖。

只支持 6 位数字的 A 股 / ETF 代码（上交所、深交所、北交所）；其他代码调用方应让用户手动填价格。
为什么是这两个源（2026-11-25 在本机和服务器上实测）：
  - 腾讯 qt.gtimg.cn：不要 Referer/Key，连续 20 次请求全部成功，字段里有最新价、今日开盘价、昨收、最高最低和行情时间。
  - 新浪 hq.sinajs.cn：必须带 Referer，否则卡住超时；容易被限流，所以只做备用。
  - 东方财富 push2：Python 直连被 TLS 指纹挡掉（RemoteDisconnected），只有 curl / curl_cffi 能通，不用。
"""
from __future__ import annotations

import logging
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("t0journal.quotes")

CN = timezone(timedelta(hours=8))            # 北京时间；中国没有夏令时，固定偏移就够，不依赖 tzdata
CODE_RE = re.compile(r"^\d{6}$")
CLOSE_MINUTE = 15 * 60                       # 15:00：A 股收盘（含集合竞价），行情时间到了这个点之后，最新价就是今日收盘价
BREAKER_SECONDS = 15.0                       # 某个行情源刚失败（超时/被拦/格式不对），这么多秒内先不去敲它，直接用备用源，免得它在限流时还被我们一直请求
CACHE_TTL = 2.0                              # 秒：同一只股票 2 秒内的重复请求直接用缓存。上游数据本身约 3 秒才更新一次，所以不管开了多少个页面，每只股票对上游最多约每 2 秒一次请求
CLOSED_TTL = 60.0                            # 秒：行情显示已收盘（今天 15:00 以后）时用这个缓存时长——价格不再变，打开页面不用每次都去问上游
HTTP_TIMEOUT = 4.0


class QuoteError(Exception):
    """取不到行情。not_found=True 表示上游明确说没有这只股票（而不是网络问题）。"""

    def __init__(self, msg: str, not_found: bool = False):
        super().__init__(msg)
        self.not_found = not_found


# 可以看 K 线的指数。指数的代码会和股票撞（000001 既是上证指数也是平安银行），所以指数一律带着交易所前缀写
INDEX_NAMES = {"sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指", "sh000688": "科创50", "bj899050": "北证50",
               "sh000300": "沪深300", "sh000016": "上证50", "sh000905": "中证500", "sh000852": "中证1000"}


def symbol(code: str) -> str | None:
    """行情源认的写法：股票 6 位代码前面加交易所前缀；名单里的指数本来就带前缀，原样用。别的都返回 None。"""
    if code in INDEX_NAMES:
        return code
    pre = market_prefix(code)
    return pre + code if pre else None


def market_prefix(code: str) -> str | None:
    """6 位代码 → 交易所前缀 sh / sz / bj；不是 6 位数字返回 None。"""
    if not CODE_RE.match(code):
        return None
    if code.startswith("92"):                # 北交所 2024 年起的新代码段
        return "bj"
    head = code[0]
    if head in "659":                        # 6xxxxx 沪市主板/科创板，5xxxxx 沪市 ETF，9xxxxx 沪市 B 股
        return "sh"
    if head in "0123":                       # 0/3 深市股票，1 深市 ETF/LOF，2 深市 B 股
        return "sz"
    if head in "48":                         # 北交所
        return "bj"
    return None


def _http_get(url: str, headers: dict[str, str], encoding: str) -> str:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:        # 固定的两个域名，URL 里只拼 6 位数字，没有 SSRF 风险
        return r.read().decode(encoding, "replace")


def _num(s: str) -> float:
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _pack(code: str, name: str, price: float, open_: float, prev: float, high: float, low: float,
          qtime: datetime | None, source: str, now: datetime,
          limit_up: float = 0.0, limit_down: float = 0.0, turnover: float = 0.0,
          free_mcap: float = 0.0, total_mcap: float = 0.0) -> dict[str, Any]:
    if price <= 0:
        raise QuoteError("上游返回的价格不可用")
    is_today = bool(qtime and qtime.date() == now.astimezone(CN).date())
    return {
        "code": code, "name": name, "price": price, "open": open_, "prev_close": prev, "high": high, "low": low,
        "quote_time": qtime.isoformat() if qtime else None,
        "quote_date": qtime.date().isoformat() if qtime else None,
        "is_today": is_today,
        "open_available": is_today and open_ > 0,        # 只有"是今天的行情且开盘价 > 0"才算有今天的开盘价（未开盘/停牌时开盘价是 0）
        # 已收盘：行情是今天的、且行情时间 ≥ 15:00。此时最新价 = 今日收盘价；盘中和中午休市（行情时间 < 15:00）都不算
        "closed": bool(is_today and qtime and qtime.hour * 60 + qtime.minute >= CLOSE_MINUTE),
        "source": source,
        # 涨停价/跌停价（交易所按板块算好的：主板和 ETF ±10%、创业板科创板 ±20%、ST ±5% 等）；备用源没有就是 None，页面不做封板提示
        "limit_up": limit_up if limit_up > 0 else None,
        "limit_down": limit_down if limit_down > 0 else None,
        # 换手率（%）= 今天到此刻的成交量 ÷ 流通股本，上游算好的；备用源没有、或者不是今天的行情，就是 None
        "turnover": turnover if turnover > 0 and is_today else None,
        # 市值（亿元）：总市值 = 现价 × 总股本，流通市值 = 现价 × 流通股本，上游算好的；备用源没有就是 None
        "total_mcap_yi": total_mcap if total_mcap > 0 else None,
        "free_mcap_yi": free_mcap if free_mcap > 0 else None,
    }


def parse_tencent(text: str, code: str, now: datetime) -> dict[str, Any]:
    """v_sz300364="51~中文在线~300364~最新价~昨收~今开~成交量(手)~...~行情时间(第31项)~涨跌~涨幅%~最高~最低~..." """
    if "v_pv_none_match" in text:
        raise QuoteError("没有找到这只股票的行情，请检查代码", not_found=True)
    m = re.search(r'="([^"]*)"', text)
    if not m or not m.group(1):
        raise QuoteError("腾讯返回了空数据")
    f = m.group(1).split("~")
    if len(f) < 35:
        raise QuoteError("腾讯返回的数据格式不对")
    qtime = None
    try:
        qtime = datetime.strptime(f[30][:14], "%Y%m%d%H%M%S").replace(tzinfo=CN)
    except ValueError:
        pass
    lu, ld = (_num(f[47]), _num(f[48])) if len(f) > 48 else (0.0, 0.0)          # 第 47/48 项：涨停价、跌停价
    turnover = _num(f[38]) if len(f) > 38 else 0.0                                # 第 38 项：换手率（%）
    free_mcap, total_mcap = (_num(f[44]), _num(f[45])) if len(f) > 45 else (0.0, 0.0)   # 第 44/45 项：流通市值、总市值（亿元）
    return _pack(code, f[1], _num(f[3]), _num(f[5]), _num(f[4]), _num(f[33]), _num(f[34]), qtime, "tencent", now, lu, ld, turnover, free_mcap, total_mcap)


def parse_sina(text: str, code: str, now: datetime) -> dict[str, Any]:
    """var hq_str_sz300364="名称,今开,昨收,最新价,最高,最低,...,日期(第31项),时间(第32项),状态," """
    m = re.search(r'="([^"]*)"', text)
    if not m or not m.group(1):
        raise QuoteError("没有找到这只股票的行情，请检查代码", not_found=True)
    f = m.group(1).split(",")
    if len(f) < 32:
        raise QuoteError("新浪返回的数据格式不对")
    qtime = None
    try:
        qtime = datetime.strptime(f[30] + " " + f[31], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN)
    except ValueError:
        pass
    return _pack(code, f[0], _num(f[3]), _num(f[1]), _num(f[2]), _num(f[4]), _num(f[5]), qtime, "sina", now)


def fetch_tencent(code: str, now: datetime) -> dict[str, Any]:
    text = _http_get(f"https://qt.gtimg.cn/q={symbol(code)}", {"User-Agent": "Mozilla/5.0"}, "gbk")
    return parse_tencent(text, code, now)


def fetch_sina(code: str, now: datetime) -> dict[str, Any]:
    text = _http_get(f"https://hq.sinajs.cn/list={symbol(code)}",
                     {"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"}, "gbk")
    return parse_sina(text, code, now)


BATCH = 50                                   # 批量取行情时一次请求最多带多少只


def parse_tencent_batch(text: str, now: datetime) -> dict[str, dict[str, Any]]:
    """一次请求多只股票：每只一句 v_sz300364="..."；查不到的那只是 v_pv_none_match="1"，这里自然就跳过了。"""
    out: dict[str, dict[str, Any]] = {}
    for m in re.finditer(r'v_[a-z]{2}(\d{6})="([^"]*)"', text):
        try:
            out[m.group(1)] = parse_tencent('="' + m.group(2) + '"', m.group(1), now)
        except QuoteError:
            continue
    return out


_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_down_until: dict[str, float] = {}           # 行情源名 → 熔断到什么时候（monotonic 秒）
_lock = threading.Lock()


def _trip(name: str) -> None:
    with _lock:
        _down_until[name] = time.monotonic() + BREAKER_SECONDS


def get_quote(code: str, now: datetime | None = None) -> dict[str, Any]:
    """取一只股票的最新行情。腾讯失败（网络/格式）才切到新浪；上游明确说"没有这只股票"就直接报错，不再试备用源。"""
    if symbol(code) is None:
        raise QuoteError("只支持 6 位数字的 A 股 / ETF 代码", not_found=False)
    mono = time.monotonic()
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > mono:
            return hit[1]
    now = now or datetime.now(CN)
    errors: list[str] = []
    result = None
    sources = (("腾讯", fetch_tencent), ("新浪", fetch_sina))
    with _lock:
        usable = [s for s in sources if _down_until.get(s[0], 0) <= mono]
    for name, fn in (usable or list(sources)):                      # 两个源都在熔断期就都试一遍，总得试
        try:
            result = fn(code, now)
            with _lock:
                _down_until.pop(name, None)                         # 成功了就解除熔断
            break
        except QuoteError as e:
            if e.not_found:
                raise
            errors.append(f"{name}：{e}")
            _trip(name)
        except Exception as e:                                       # 超时、断连、解码等
            errors.append(f"{name}：{type(e).__name__}")
            log.warning("行情源 %s 失败 code=%s: %r", name, code, e)
            _trip(name)
    if result is None:
        raise QuoteError("行情源暂时都取不到（" + "；".join(errors) + "）")
    with _lock:
        if len(_cache) > 500:
            for k in [k for k, v in _cache.items() if v[0] <= mono]:
                _cache.pop(k, None)
        _cache[code] = (mono + (CLOSED_TTL if result.get("closed") else CACHE_TTL), result)   # 已收盘：价格不会再变，缓存久一点
    return result


def get_quotes(codes: list[str], now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """批量取行情（我的持仓用）：所有代码拼进一个请求，不管持有多少只，对上游都只是一两次请求。
    返回 代码 → 行情；查不到的代码不在结果里。只走腾讯；它不通就报错，由调用方决定怎么提示。和单只行情共用缓存。"""
    want = list(dict.fromkeys(c for c in codes if market_prefix(c)))
    mono = time.monotonic()
    out: dict[str, dict[str, Any]] = {}
    with _lock:
        for c in want:
            hit = _cache.get(c)
            if hit and hit[0] > mono:
                out[c] = hit[1]
    need = [c for c in want if c not in out]
    now = now or datetime.now(CN)
    for i in range(0, len(need), BATCH):
        part = need[i:i + BATCH]
        try:
            text = _http_get("https://qt.gtimg.cn/q=" + ",".join(market_prefix(c) + c for c in part), {"User-Agent": "Mozilla/5.0"}, "gbk")   # type: ignore[operator]
            got = parse_tencent_batch(text, now)
        except Exception as e:
            log.warning("批量行情失败 n=%d: %r", len(part), e)
            raise QuoteError("行情暂时取不到，请稍后再试")
        with _lock:
            for c, q in got.items():
                if c in part:
                    out[c] = q
                    _cache[c] = (time.monotonic() + (CLOSED_TTL if q.get("closed") else CACHE_TTL), q)
    return out
