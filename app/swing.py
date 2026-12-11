"""短线筛选：把用户贴的那篇 A 股短线文章里的"买点 / 离场信号"写成可以算的条件，逐只股票对照。

只做一件事：说清楚"这只股票现在符合文章里的哪几条"。不判断好坏、不预测涨跌，不是投资建议。
文章里用的是日线级别的量价和均线，这里也只用日 K（腾讯财经，前复权）；分时图上的两条（分时承接、分时走弱）要看盘中走势，这里不算。

文章里没给具体数字的地方，这里补了阈值（都写在下面的常量里，页面上也照实列出来）：
  放量突破  收盘价站上前 20 个交易日的最高价、当天收阳、成交量 ≥ 前 5 日均量的 1.5 倍；"箱体震荡"取前 20 日振幅 ≤ 30%
  突破回踩  昨天是放量突破，今天缩量（量比昨天小），最低价和收盘价都没跌回突破位
  缩量回踩  上升趋势（10 日线在 20 日线上方、20 日线比 5 天前高）里连跌 2~3 天，量缩到近 10 天最低（或不到近 10 日均量的六成），
            最低价碰到 5 / 10 / 20 日线附近（上方 2% 以内），收盘没有跌破（不低于均线的 99%）
  放量滞涨  之前 5 天涨了 ≥ 10%，当天换手率 ≥ 20% 或成交量是近 60 天最大，上影线 ≥ 昨收的 3% 且不比实体短
  跌破 5 日线  昨天收在 5 日线上，今天收在 5 日线下
  横盘无量  最近 3 天振幅 ≤ 4%、涨跌 ≤ 2%，每天的量都不超过再往前 5 天的均量（文章里"时间止损"说的情形）
  固定止损  有持仓成本时，亏损 ≥ 5%（文章给的红线是 5%~7%）
盘中成交量还没走完：按已经过去的交易时间折算成全天（量 ÷ 已过去的比例）再比，开盘头 10 分钟不比量。

全市场扫描：从腾讯的排行接口按成交额从大到小取，只留文章说的"活跃股"（换手率 ≥ 2%、成交额 ≥ 1 亿、非 ST），
逐只对照买点条件，放在后台线程里跑，结果缓存起来。

对上游要客气：实测一次性并发取上千只股票的日 K，腾讯会把那个地址整个拒掉（501），连带别的页面的日 K 也取不到。所以：
  历史日 K 每只股票只取一次，之后一直存着用（文件里），每天收盘后自己把当天那根接上去；要取也是限速的（每秒 2 只）、连续失败就停，不硬撞；
  今天这一根用批量行情拼（一次请求几十只），之后的每次扫描只有二三十个请求。
"""
from __future__ import annotations

import json
import os
import logging
import threading
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from . import klines, quotes
from .quotes import QuoteError, _http_get

CN = ZoneInfo("Asia/Shanghai")
UA = {"User-Agent": "Mozilla/5.0"}
RANK_URL = ("https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList?_appver=11.17.0&board_code=aStock"
            "&sort_type=turnover&direct=down&offset={offset}&count={count}")
KLINE_URLS = ("https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{n},qfq",              # 不用页面上日 K 用的那个地址，万一被限也不连累页面
              "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{n},qfq")
QUOTE_URL = "https://qt.gtimg.cn/q="
QUOTE_BATCH = 60
HIST_RATE = 2.0                  # 历史日 K 每秒最多取几只
URL_GIVE_UP = 5                  # 某个日 K 地址连续失败这么多次：这一轮扫描里不再用它
KEEP_DAYS = 30                   # 存着的历史里，这么多天没再进过活跃股名单的股票清掉
GIVE_UP = 15                     # 连续这么多只取不到就停（多半是被上游限了，再撞只会更糟）
log = logging.getLogger("t0.swing")

PAGE = 200
MAX_PAGES = 30
MAX_POOL = 800                   # 一次最多对照多少只（按成交额从大到小）
SCAN_BARS = 80
MIN_BARS = 30                    # 上市不到 30 个交易日的不比
WORKERS = 4

MIN_TURNOVER = 2.0               # 活跃股：换手率 ≥ 2%
MIN_AMOUNT_WAN = 10000.0         # 活跃股：成交额 ≥ 1 亿（排行接口里的单位是万元）
ACTIVE = (5.0, 15.0)             # 文章说活跃短线股的换手率一般在 5%~15%
BREAK_DAYS = 20
BREAK_VOL = 1.5
BOX_MAX = 0.30
NEAR_MA = 0.02
HOLD_MA = 0.99
SHRINK = 0.6
STALL_GAIN = 10.0
STALL_TURNOVER = 20.0
STALL_SHADOW = 0.03
FLAT_RANGE = 0.04
FLAT_MOVE = 0.02
STOP_LOSS = -5.0

FRESH_TRADING = 1800.0           # 盘中：每 30 分钟自动扫一次
SCAN_FROM, SCAN_TO = 9 * 60 + 40, 15 * 60 + 5      # 盘中自动扫描的时段。开盘头 10 分钟不比量、扫了也是空的，所以从 9:40 起；15:05 以后扫的那次算收盘结果
RETRY_GAP = 600.0                # 自动扫描失败后，过 10 分钟再试（不追着上游撞）
TICK = 30.0                      # 后台多久看一次"该不该扫了"
RESCAN_GAP = 60.0                # 手动重扫最快一分钟一次

NAMES = {
    "breakout": "放量突破", "retest": "突破后缩量回踩", "pullback": "缩量回踩均线",
    "stall": "放量滞涨 / 长上影", "below_ma5": "跌破 5 日线", "flat": "横盘无量", "stop": "到了固定止损线",
}
BUY = ("breakout", "retest", "pullback")
# 离场信号的力度：文章对每一条的用词轻重不一样，原话照抄。只是文章的说法，亮了该不该走由用户自己定
FORCE = {
    "stop": "力度最硬，文章原话“无条件离场”",
    "stall": "止盈离场，文章原话“主力在借机派发”",
    "below_ma5": "离场避险，文章原话“先出来避险”",
    "flat": "力度最轻，是效率问题不是风险，文章原话“换股或先空仓观望”",
}

_lock = threading.Lock()
_state: dict[str, Any] = {"running": False, "result": None, "done": 0, "total": 0, "error": None, "last_start": 0.0}


def _mean(a: list[float]) -> float:
    return sum(a) / len(a)


def day_fraction(now: datetime, last_bar_date: str) -> float | None:
    """今天这根日 K 走完了多少（0~1）。最后一根不是今天的，或者已经收盘：1。开盘头 10 分钟：None（不比量）。"""
    if last_bar_date != now.date().isoformat():
        return 1.0
    m = now.hour * 60 + now.minute
    done = min(max(m - 570, 0), 120) + min(max(m - 780, 0), 120)      # 9:30~11:30、13:00~15:00
    if done >= 240:
        return 1.0
    return None if done < 10 else done / 240


def trading_now(now: datetime) -> bool:
    return now.weekday() < 5 and 9 * 60 + 25 <= now.hour * 60 + now.minute < 15 * 60 + 5


def analyze(bars: list[dict[str, Any]], frac: float | None = 1.0, turnover: float | None = None,
            cost: float | None = None) -> dict[str, Any] | None:
    """一只股票对照所有条件。bars 是日 K（旧 → 新），最后一根是今天（盘中就是没走完的）。"""
    n = len(bars)
    if n < MIN_BARS:
        return None
    o, h, lo, c, v = ([float(b[k]) for b in bars] for k in ("o", "h", "l", "c", "v"))
    i = n - 1
    ev = v[i] / frac if frac else None                                  # 今天的量：盘中折算成全天

    def ma(k: int, at: int) -> float:
        return _mean(c[at - k + 1:at + 1])

    def breakout_at(at: int, vol: float | None) -> float | None:
        """这一天是不是放量突破；是的话返回突破位（之前 20 天的最高价）。"""
        hi, low = max(h[at - BREAK_DAYS:at]), min(lo[at - BREAK_DAYS:at])
        if vol is None or not (c[at] > hi and c[at] > o[at] and hi / low - 1 <= BOX_MAX and vol >= BREAK_VOL * _mean(v[at - 5:at])):
            return None
        return hi

    ma5, ma10, ma20, ma5y = ma(5, i), ma(10, i), ma(20, i), ma(5, i - 1)
    avg5 = _mean(v[i - 5:i])
    sig: list[dict[str, Any]] = []

    level = breakout_at(i, ev)
    if level is not None:
        sig.append({"key": "breakout", "level": round(level, 3),
                    "detail": f"收盘 {c[i]:.2f} 站上前 {BREAK_DAYS} 日最高 {level:.2f}，量是前 5 日均量的 {ev / avg5:.1f} 倍"})
    prev = breakout_at(i - 1, v[i - 1])
    if prev is not None and ev is not None and ev < v[i - 1] and lo[i] >= prev and c[i] >= prev:
        sig.append({"key": "retest", "level": round(prev, 3),
                    "detail": f"昨天放量突破 {prev:.2f}，今天量是昨天的 {ev / v[i - 1]:.0%}，最低 {lo[i]:.2f} 没跌回突破位"})

    def down_streak(at: int) -> int:
        k = 0
        while at - k > 0 and c[at - k] < c[at - k - 1]:
            k += 1
        return k

    d0 = down_streak(i)
    streak = d0 if d0 else down_streak(i - 1)                             # 今天没再跌（止跌）就数到昨天
    if ev is not None and ma10 > ma20 and ma20 > ma(20, i - 5) and streak in (2, 3):
        shrunk = ev <= min(v[i - 9:i]) or ev <= SHRINK * _mean(v[i - 10:i])
        near = [(name, m) for name, m in (("5 日线", ma5), ("10 日线", ma10), ("20 日线", ma20)) if lo[i] <= m * (1 + NEAR_MA) and c[i] >= m * HOLD_MA]
        if shrunk and near:
            name, m = max(near, key=lambda x: x[1])
            sig.append({"key": "pullback", "level": round(m, 3),
                        "detail": f"上升趋势里连跌 {streak} 天{'' if d0 else '后今天止跌'}，量缩到近 10 日均量的 {ev / _mean(v[i - 10:i]):.0%}，最低 {lo[i]:.2f} 回踩{name} {m:.2f} 没破"})

    gain5 = (c[i - 1] / c[i - 6] - 1) * 100
    shadow, body = (h[i] - max(o[i], c[i])) / c[i - 1], abs(c[i] - o[i]) / c[i - 1]
    heavy = (turnover is not None and turnover >= STALL_TURNOVER) or (ev is not None and ev >= max(v[max(0, i - 60):i]))
    if gain5 >= STALL_GAIN and heavy and shadow >= STALL_SHADOW and shadow >= body:
        sig.append({"key": "stall", "detail": f"之前 5 天涨了 {gain5:.1f}%，今天{'换手率 %.1f%%' % turnover if turnover and turnover >= STALL_TURNOVER else '成交量是近 60 天最大'}，上影线占昨收的 {shadow:.1%}"})
    if c[i] < ma5 and c[i - 1] >= ma5y:
        sig.append({"key": "below_ma5", "level": round(ma5, 3), "detail": f"昨天收在 5 日线上，今天 {c[i]:.2f} 在 5 日线 {ma5:.2f} 下方{'（盘中，收盘才算数）' if frac != 1.0 else ''}"})
    vols3 = [v[i - 2], v[i - 1], ev if ev is not None else v[i]]
    if (max(h[i - 2:i + 1]) / min(lo[i - 2:i + 1]) - 1 <= FLAT_RANGE and abs(c[i] / c[i - 3] - 1) <= FLAT_MOVE
            and max(vols3) <= _mean(v[i - 7:i - 2])):
        sig.append({"key": "flat", "detail": f"最近 3 天振幅 {max(h[i - 2:i + 1]) / min(lo[i - 2:i + 1]) - 1:.1%}、涨跌 {c[i] / c[i - 3] - 1:+.1%}，量都没超过之前 5 天的均量"})
    pnl = None
    if cost and cost > 0:
        pnl = round((c[i] / cost - 1) * 100, 2)
        if pnl <= STOP_LOSS:
            sig.append({"key": "stop", "detail": f"成本 {cost:.2f}，现在亏 {abs(pnl):.1f}%，到了文章说的 5%~7% 止损线"})
    for s in sig:
        s["name"], s["side"] = NAMES[s["key"]], "buy" if s["key"] in BUY else "sell"
        if s["key"] in FORCE:
            s["force"] = FORCE[s["key"]]
    bull = ma5 > ma10 > ma20 and ma5 > ma5y
    active = turnover is not None and ACTIVE[0] <= turnover <= ACTIVE[1]
    part = "（盘中，到现在为止）" if frac != 1.0 else ""
    exits = [s["name"] for s in sig if s["key"] in ("stall", "below_ma5")]
    # 文章对"进场"提的几条前提，逐条核对。只是把文章的话对一遍，齐不齐都不是买卖结论
    checks = [
        {"key": "pattern", "name": "出现买点形态", "ok": any(s["side"] == "buy" for s in sig),
         "detail": "、".join(s["name"] for s in sig if s["side"] == "buy") or "三种买点形态都没出现"},
        {"key": "trend", "name": "均线多头排列", "ok": bull,
         "detail": "5 日线在 10 日线上方且向上" if bull else "文章：均线多头排列才适合做多，向下压制时尽量不碰"},
        {"key": "active", "name": "换手率 5%~15%", "ok": active,
         "detail": "换手率取不到" if turnover is None else f"换手率 {turnover:.1f}%{part}"},
        {"key": "no_exit", "name": "没有离场信号", "ok": not exits and c[i] >= ma5,
         "detail": "；".join(f"{s['name']}（{s['force']}）" for s in sig if s["key"] in ("stall", "below_ma5")) if exits else ("收盘在 5 日线下方" if c[i] < ma5 else "没有放量滞涨，也没跌破 5 日线")},
    ]
    return {
        "checks": checks, "checks_ok": sum(1 for k in checks if k["ok"]), "all_ok": all(k["ok"] for k in checks),
        "date": bars[i]["t"], "price": round(c[i], 3), "pct": round((c[i] / c[i - 1] - 1) * 100, 2),
        "ma5": round(ma5, 3), "ma10": round(ma10, 3), "ma20": round(ma20, 3),
        "bull": bull,                           # 均线多头排列：5 日线在 10 日线上、10 日线在 20 日线上，且 5 日线向上
        "above_ma5": c[i] >= ma5,
        "vol_ratio": None if ev is None else round(ev / avg5, 2),            # 今天的量（盘中折算）÷ 前 5 日均量
        "turnover": turnover, "active": active,
        "pnl_pct": pnl, "signals": sig,
    }


def parse_rank(text: str) -> tuple[list[dict[str, Any]], int]:
    """排行接口的一页 → ([{sym, code, name, price, pct, turnover, amount_wan, st, halted}], 全市场总数)。"""
    try:
        d = json.loads(text)["data"]
        rows, total = d["rank_list"], int(d.get("total") or 0)
        out = []
        for r in rows:
            sym, name = str(r["code"]), str(r["name"])
            if len(sym) != 8 or not sym[2:].isdigit():
                continue
            out.append({"sym": sym, "code": sym[2:], "name": name, "price": float(r["zxj"]), "pct": float(r["zdf"]),
                        "turnover": float(r["hsl"]), "amount_wan": float(r["turnover"]),
                        "st": "ST" in name.upper() or "退" in name, "halted": bool(str(r.get("state") or "").strip())})
        return out, total
    except Exception:
        raise QuoteError("排行数据的格式不对，暂时扫不了")


def fetch_pool() -> tuple[list[dict[str, Any]], int]:
    """全市场按成交额从大到小翻页，只留活跃股。返回（要对照的股票，全市场股票数）。"""
    pool: list[dict[str, Any]] = []
    total = 0
    for p in range(MAX_PAGES):
        rows, total = parse_rank(_http_get(RANK_URL.format(offset=p * PAGE, count=PAGE), UA, "utf-8"))
        pool += [r for r in rows if r["turnover"] >= MIN_TURNOVER and r["amount_wan"] >= MIN_AMOUNT_WAN and not r["st"] and not r["halted"]]
        if len(rows) < PAGE or rows[-1]["amount_wan"] < MIN_AMOUNT_WAN or len(pool) >= MAX_POOL:
            break
    return pool[:MAX_POOL], total


_hist: dict[str, tuple[str, list[dict[str, Any]]]] = {}       # 代码 → (哪天取的, 日 K)。历史 K 线一天只取一次
_rate_lock = threading.Lock()
_next_at = [0.0]


def _throttle() -> None:
    """全局限速：两次取历史日 K 之间至少隔 1 / HIST_RATE 秒。"""
    with _rate_lock:
        now = time.monotonic()
        wait = _next_at[0] - now
        _next_at[0] = max(now, _next_at[0]) + 1.0 / HIST_RATE
    if wait > 0:
        time.sleep(wait)


_url_fail: dict[str, int] = {}                                  # 日 K 地址 → 连续失败次数（每轮扫描开始时清零）


def _gap_ok(last: str, today: str) -> bool:
    """存着的最后一根和今天之间没有漏掉工作日（只隔着周末算连续；隔着节假日的话宁可重取）。"""
    try:
        d, end = date.fromisoformat(last) + timedelta(days=1), date.fromisoformat(today)
    except ValueError:
        return False
    while d < end:
        if d.weekday() < 5:
            return False
        d += timedelta(days=1)
    return True


def _history(row: dict[str, Any], bar: dict[str, Any]) -> list[dict[str, Any]]:
    """今天之前的日 K。历史不会变，所以取过一次就一直存着用，每天收盘后自己把当天那根接上去（见 run_scan），不再去问上游。
    只有三种情况才去取：没存过；中间漏了交易日；存着的最后一根收盘价和行情里的"昨收"对不上（除权除息后前复权价整体变了）。"""
    hit = _hist.get(row["sym"])
    if hit:
        before = [b for b in hit[1] if b["t"] < bar["t"]]
        pc = bar.get("pc") or 0
        if len(before) >= MIN_BARS - 1 and _gap_ok(before[-1]["t"], bar["t"]) and pc > 0 and abs(before[-1]["c"] / pc - 1) < 0.002:
            return before
    last: Exception | None = None
    for url in KLINE_URLS:
        if _url_fail.get(url, 0) >= URL_GIVE_UP:
            continue
        _throttle()
        try:
            bars = klines.parse_tencent_day(_http_get(url.format(sym=row["sym"], n=SCAN_BARS), UA, "utf-8"), row["code"])["bars"]
            _url_fail[url] = 0
            _hist[row["sym"]] = (bar["t"], bars)
            return [b for b in bars if b["t"] < bar["t"]]
        except QuoteError as e:
            if e.not_found:
                raise
            last = e
        except Exception as e:
            last = e
            _url_fail[url] = _url_fail.get(url, 0) + 1
    raise last or QuoteError("取不到日 K")


def parse_today(text: str) -> dict[str, dict[str, Any]]:
    """批量行情 → 代码(带前缀) → 今天这一根日 K。没开盘 / 停牌（开盘价是 0）的不要。"""
    out: dict[str, dict[str, Any]] = {}
    for part in text.split(";"):
        if '="' not in part:
            continue
        head, body = part.split('="', 1)
        f = body.split("~")
        try:
            sym, ts = head.strip().split("v_", 1)[1], f[30]
            o, h, low, c, v = float(f[5]), float(f[33]), float(f[34]), float(f[3]), float(f[6])
            if len(ts) < 8 or min(o, h, low, c) <= 0 or h < low:
                continue
            out[sym] = {"t": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}", "o": o, "h": h, "l": low, "c": c, "v": v, "pc": float(f[4] or 0)}
        except (IndexError, ValueError):
            continue
    return out


def fetch_today(pool: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(pool), QUOTE_BATCH):
        out.update(parse_today(_http_get(QUOTE_URL + ",".join(r["sym"] for r in pool[i:i + QUOTE_BATCH]), UA, "gbk")))
    return out


def _scan_one(row: dict[str, Any], now: datetime, bar: dict[str, Any]) -> dict[str, Any] | None:
    """取不到历史日 K 会抛异常（调用方记一笔"没取到"）；取到了但不符合任何买点条件返回 None。"""
    bars = _history(row, bar) + [{k: bar[k] for k in ("t", "o", "h", "l", "c", "v")}]           # 历史 + 行情拼出来的今天这一根
    a = analyze(bars, day_fraction(now, bar["t"]), row["turnover"])
    if not a:
        return None
    a["signals"] = [s for s in a["signals"] if s["side"] == "buy"]          # 全市场只对照买点条件；离场信号只对自己的股票有意义
    if not a["signals"]:
        return None
    return dict(a, code=row["code"], name=row["name"], amount_yi=round(row["amount_wan"] / 1e4, 2))


def run_scan(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(CN)
    pool, total = fetch_pool()
    today_bars = fetch_today(pool)
    pool = [r for r in pool if r["sym"] in today_bars]
    _url_fail.clear()
    with _lock:
        _state["done"], _state["total"] = 0, len(pool)
    failed, streak = [0], [0]

    def one(row: dict[str, Any]) -> dict[str, Any] | None:
        r = None
        if streak[0] < GIVE_UP:
            try:
                r = _scan_one(row, now, today_bars[row["sym"]])
                streak[0] = 0
            except Exception:
                failed[0] += 1
                streak[0] += 1
        else:
            failed[0] += 1
        with _lock:
            _state["done"] += 1
        return r

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        hits = [r for r in ex.map(one, pool) if r]
    if streak[0] >= GIVE_UP and not hits:
        raise QuoteError("上游暂时不给日 K 线，这次没扫成，过一会儿再试")
    hits.sort(key=lambda x: -x["amount_yi"])
    dates = [b["t"] for b in today_bars.values()]
    data_date = max(set(dates), key=dates.count) if dates else ""          # 行情是哪天的（节假日、周末扫到的是上一个交易日）
    today = now.date().isoformat()
    if not (in_session(now) and data_date == today):                       # 这一天已经走完：把这根接到存着的历史后面，下个交易日就不用再取
        for r in pool:
            hit, b = _hist.get(r["sym"]), today_bars[r["sym"]]
            if hit:
                _hist[r["sym"]] = (b["t"], ([x for x in hit[1] if x["t"] < b["t"]] + [{k: b[k] for k in ("t", "o", "h", "l", "c", "v")}])[-SCAN_BARS:])
    old = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    for k in [k for k, v in _hist.items() if v[0] < old]:
        _hist.pop(k, None)                                                 # 很久没再进名单的：清掉，文件不会越长越大
    return {"at": now.strftime("%Y-%m-%d %H:%M"), "day": today, "data_date": data_date,
            "trading": in_session(now) and data_date == today, "market_total": total, "pool": len(pool), "failed": failed[0],
            "items": hits, "all_ok": sum(1 for x in hits if x["all_ok"]),
            "counts": {k: sum(1 for x in hits if any(s["key"] == k for s in x["signals"])) for k in BUY},
            "finished": time.time()}


def in_session(now: datetime) -> bool:
    return now.weekday() < 5 and SCAN_FROM <= now.hour * 60 + now.minute < SCAN_TO


def _fresh(result: dict[str, Any] | None, now: datetime) -> bool:
    """上一次的结果还能不能接着用（能用就不扫）：
      盘中（9:40~15:05）：今天扫的、不到 30 分钟；或者今天扫过、发现今天根本没开市（节假日）；
      收盘后：今天收盘后扫过一次就行；
      其余时间（晚上、周末、第二天 9:40 以前）：有结果就一直用，不扫。"""
    if not result:
        return False
    today = now.date().isoformat()
    same_day = result.get("day") == today
    if in_session(now):
        if same_day and result.get("data_date") != today:
            return True
        return same_day and bool(result["trading"]) and time.time() - result["finished"] < FRESH_TRADING
    if now.weekday() < 5 and now.hour * 60 + now.minute >= SCAN_TO:
        return same_day and not result["trading"]
    return True


def cache_path() -> Path | None:
    """扫描结果和当天取过的历史日 K 存在这个文件里，服务重启（比如部署）后接着用，不用重扫。T0_SWING_CACHE 设成空就不存。"""
    p = os.environ.get("T0_SWING_CACHE")
    if p == "":
        return None
    return Path(p) if p else Path(__file__).resolve().parents[1] / ".cache" / "swing.json"


def save_cache() -> None:
    p = cache_path()
    if not p:
        return
    try:
        with _lock:
            data = {"result": _state["result"], "hist": {k: [v[0], v[1]] for k, v in _hist.items()}}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")
        os.replace(tmp, p)
    except Exception:
        log.exception("短线筛选的结果没存下来")


def load_cache() -> None:
    p = cache_path()
    if not p or not p.exists():
        return
    try:
        data = json.loads(p.read_text("utf-8"))
        res = data.get("result")
        with _lock:
            if isinstance(res, dict) and "items" in res and "finished" in res and _state["result"] is None:
                _state["result"] = res
            for k, v in (data.get("hist") or {}).items():
                _hist.setdefault(k, (v[0], v[1]))
    except Exception:
        log.exception("短线筛选的缓存文件读不了，当作没有")


def _worker(now: datetime | None = None) -> None:
    try:
        result, err = run_scan(now), None
    except QuoteError as e:
        result, err = None, str(e)
    except Exception:
        result, err = None, "扫描中途出错了，过一会儿再试"
    with _lock:
        if result:
            _state["result"] = result
        _state["error"], _state["running"] = err, False
    if result:
        save_cache()


def get_scan(force: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """拿扫描结果：总是马上返回上一次的（或空的）连同进度，打开页面不会因此重扫。
    只有三种情况会在后台开始扫：手动点了重新扫描；盘中满 30 分钟 / 收盘后还没扫过（见 _fresh）；一个结果都还没有。
    平时是后台的 auto_loop 每半分钟来问一次，所以不用等有人打开页面。"""
    given = now
    now = now or datetime.now(CN)
    with _lock:
        res = _state["result"]
        mono = time.monotonic()
        want = (force and mono - _state["last_start"] >= RESCAN_GAP) or not _fresh(res, now)
        gap = RESCAN_GAP if force else RETRY_GAP
        if want and not _state["running"] and not (_state["error"] and mono - _state["last_start"] < gap):
            _state.update(running=True, error=None, done=0, total=0, last_start=mono)
            threading.Thread(target=_worker, args=(given,), daemon=True).start()
        out = {"running": _state["running"], "done": _state["done"], "total": _state["total"], "error": _state["error"]}
    out["result"] = None if res is None else {k: v for k, v in res.items() if k != "finished"}
    return out


_auto_started = [False]


def auto_loop() -> None:
    while True:
        try:
            get_scan()
        except Exception:
            log.exception("短线筛选自动扫描出错")
        time.sleep(TICK)


def start_auto() -> None:
    """服务启动时调一次：先把上次存下来的结果读回来，再起后台线程（盘中每 30 分钟、收盘后一次自动扫描）。
    T0_SWING_AUTO=0 可以关掉后台线程（测试里关着）。"""
    load_cache()
    if os.environ.get("T0_SWING_AUTO") == "0" or _auto_started[0]:
        return
    _auto_started[0] = True
    threading.Thread(target=auto_loop, daemon=True, name="swing-auto").start()


def mine(items: list[dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
    """自己的股票和持仓：买点、离场信号都对照。items = [{code, name, cost(可无), shares(可无)}]。"""
    now = now or datetime.now(CN)

    def one(it: dict[str, Any]) -> dict[str, Any]:
        base = {"code": it["code"], "name": it.get("name") or "", "cost": it.get("cost"), "shares": it.get("shares")}
        try:
            bars = klines.get_kline(it["code"], "day")["bars"]
            turnover = None
            try:
                q = quotes.get_quote(it["code"])
                turnover = q.get("turnover") if q.get("quote_date") == bars[-1]["t"] else None
                base["name"] = q.get("name") or base["name"]
            except Exception:
                pass
            a = analyze(bars, day_fraction(now, bars[-1]["t"]), turnover, it.get("cost"))
            return dict(base, **a) if a else dict(base, error="上市时间太短，日 K 不够 30 根")
        except QuoteError as e:
            return dict(base, error=str(e))
        except Exception:
            return dict(base, error="这只的数据暂时取不到")

    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(WORKERS, len(items))) as ex:
        return list(ex.map(one, items))


RULES = [
    {"key": "breakout", "side": "buy", "name": NAMES["breakout"], "text": f"收盘价站上前 {BREAK_DAYS} 个交易日的最高价，当天收阳，成交量 ≥ 前 5 日均量的 {BREAK_VOL} 倍；之前 {BREAK_DAYS} 日的振幅 ≤ {BOX_MAX:.0%}（算作箱体震荡）。"},
    {"key": "retest", "side": "buy", "name": NAMES["retest"], "text": "昨天是放量突破，今天的量比昨天小，最低价和收盘价都没有跌回突破位。"},
    {"key": "pullback", "side": "buy", "name": NAMES["pullback"], "text": f"10 日线在 20 日线上方且 20 日线向上，连跌 2~3 天（或跌完今天止跌），量缩到近 10 天最低或不到近 10 日均量的 {SHRINK:.0%}，最低价碰到 5 / 10 / 20 日线上方 {NEAR_MA:.0%} 以内且收盘没破。"},
    {"key": "stall", "side": "sell", "name": NAMES["stall"], "text": f"之前 5 天涨了 ≥ {STALL_GAIN:.0f}%，当天换手率 ≥ {STALL_TURNOVER:.0f}% 或成交量是近 60 天最大，上影线 ≥ 昨收的 {STALL_SHADOW:.0%} 且不比实体短。"},
    {"key": "below_ma5", "side": "sell", "name": NAMES["below_ma5"], "text": "昨天收在 5 日线上，今天收在 5 日线下（盘中只是暂时的，收盘才算）。"},
    {"key": "flat", "side": "sell", "name": NAMES["flat"], "text": f"最近 3 天振幅 ≤ {FLAT_RANGE:.0%}、涨跌 ≤ {FLAT_MOVE:.0%}，每天的量都不超过再往前 5 天的均量——文章里「时间止损」说的情形。"},
    {"key": "stop", "side": "sell", "name": NAMES["stop"], "text": f"在「我的持仓」里填了成本的股票，亏损 ≥ {abs(STOP_LOSS):.0f}%（文章给的红线是 5%~7%）。"},
]
