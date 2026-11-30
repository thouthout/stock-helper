"""别人推荐的股票，先自查一遍：把这只股票和「被集中炒作、拉高出货的股票」常见的几个特征逐条对一下。只用标准库。

思路来自开源项目 wbh604/uzi-skill 的 trap-detector（MIT License，Copyright (c) 2026 Float Future）：它列了 8 个信号，
其中大部分要靠搜索社交平台才能查。这里没有联网搜索，所以分成两部分：
  - 能用公开行情数据核对的 7 条，逐条给出"符合 / 不符合 / 查不了"和依据的数字；
  - 查不了的几条（有没有很多账号同时推荐、有没有拉群、有没有"老师"），原样列给用户自己留意。
另外看用户是怎么听说这只股票的：话里有"群里""老师带""内幕""稳赚"这类词，本身就是一个特征。

结论只说"重合了几条"，不说"是不是骗局"：重合多不等于一定有问题，重合少也不等于安全。阈值是本项目自己定的经验值，写在 RULES 里。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import date, timedelta
from typing import Any

from . import lhb
from .quotes import QuoteError, _http_get, _num, market_prefix

UA = {"User-Agent": "Mozilla/5.0"}
CACHE_TTL = 300.0
RULES = {
    "rise_5d": 25.0,          # 近 5 个交易日累计涨幅 ≥ 这个百分比
    "rise_10d": 40.0,         # 或近 10 个交易日 ≥ 这个百分比
    "limit_ups_10d": 3,       # 近 10 个交易日涨停次数 ≥
    "small_mcap_yi": 30.0,    # 流通市值（亿元）<
    "turnover": 20.0,         # 最近一个交易日换手率（%）≥
    "vol_ratio": 3.0,         # 或最近一天成交量 ≥ 前 20 天均量的几倍
    "lhb_30d": 3,             # 近 30 天上龙虎榜的天数 ≥
}
# 用户转述里的典型话术：前一组是"消息从哪来"，后一组是"许诺了什么"
HEARD_WORDS = ("群里", "群友", "老师", "带单", "跟单", "荐股", "直播间", "朋友推荐", "朋友说", "网友", "小红书", "抖音", "快手", "大V", "博主", "客服", "助理")
PROMISE_WORDS = ("内幕", "稳赚", "必涨", "翻倍", "暴涨", "保本", "包赚", "马上拉", "主力建仓", "庄家", "最后机会", "赶紧上车")
CANNOT_CHECK = [
    "是不是有很多账号在同一段时间推荐这只股票，而且说法差不多",
    "推荐的人有没有让你加群、进直播间、下载某个 App，或者要收费",
    "有没有「老师」「股神」这类人设，晒过去的盈利截图",
    "是不是在好几个平台上同时看到",
    "公司或交易所有没有发过澄清、辟谣或监管问询的公告",
]

_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    v = fn()
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        _cache[key] = (time.monotonic() + CACHE_TTL, v)
    return v


def parse_basic(text: str) -> dict[str, Any]:
    """腾讯行情那一长串里的：名称、现价、换手率(38)、市盈率 TTM(39)、流通市值(44，亿)、总市值(45，亿)。"""
    m = re.search(r'="([^"]*)"', text)
    f = m.group(1).split("~") if m else []
    if len(f) < 46 or not f[1]:
        raise QuoteError("没有找到这只股票的行情，请检查代码", not_found=True)
    return {"name": f[1].replace(" ", ""), "price": _num(f[3]), "turnover_pct": _num(f[38]) or None, "pe_ttm": _num(f[39]) if f[39] not in ("", "0.00") else None,
            "free_mcap_yi": _num(f[44]) or None, "total_mcap_yi": _num(f[45]) or None}


def parse_daily(text: str, sym: str) -> list[dict[str, Any]]:
    """日 K（前复权）：[日期, 开, 收, 高, 低, 量]。"""
    try:
        d = json.loads(text)["data"][sym]
        rows = d.get("qfqday") or d.get("day") or []
        out = [{"d": r[0], "o": float(r[1]), "c": float(r[2]), "h": float(r[3]), "l": float(r[4]), "v": float(r[5])} for r in rows]
        if any(x["c"] <= 0 for x in out):
            raise ValueError("bad price")
        return out
    except Exception:
        raise QuoteError("日 K 线暂时取不到")


def limit_pct(code: str, name: str) -> float:
    if "ST" in name.upper():
        return 5.0
    if code.startswith(("30", "68")):
        return 20.0
    if market_prefix(code) == "bj":
        return 30.0
    return 10.0


def heard_hits(text: str) -> dict[str, list[str]]:
    t = text or ""
    return {"source": [w for w in HEARD_WORDS if w in t], "promise": [w for w in PROMISE_WORDS if w in t]}


def evaluate(code: str, basic: dict[str, Any], bars: list[dict[str, Any]], lhb_days: int | None, heard: str, today: date) -> dict[str, Any]:
    """纯计算：把数据对到 7 条特征上。数据不够的那条记成"查不了"，不算符合也不算不符合。"""
    sig: list[dict[str, Any]] = []

    def add(name: str, hit: bool | None, evidence: str):
        sig.append({"feature": name, "result": "查不了" if hit is None else ("符合" if hit else "不符合"), "evidence": evidence})

    n = len(bars)
    chg = lambda k: round((bars[-1]["c"] / bars[-1 - k]["c"] - 1) * 100, 2) if n > k else None     # noqa: E731
    c5, c10 = chg(5), chg(10)
    if c5 is None:
        add("短期涨幅很大", None, "日 K 线不够 5 个交易日")
    else:
        add("短期涨幅很大", c5 >= RULES["rise_5d"] or (c10 is not None and c10 >= RULES["rise_10d"]),
            f"近 5 个交易日累计 {c5:+.2f}%" + (f"，近 10 个交易日 {c10:+.2f}%" if c10 is not None else "") + f"（标准：5 日 ≥ {RULES['rise_5d']:.0f}% 或 10 日 ≥ {RULES['rise_10d']:.0f}%）")
    lp = limit_pct(code, basic["name"])
    if n < 3:
        add("连续涨停", None, "日 K 线太少")
    else:
        last = bars[-11:]
        ups = sum(1 for a, b in zip(last, last[1:]) if (b["c"] / a["c"] - 1) * 100 >= lp - 0.25)
        add("连续涨停", ups >= RULES["limit_ups_10d"], f"近 {len(last) - 1} 个交易日里有 {ups} 天收在涨停附近（这只股票的涨停幅度是 {lp:.0f}%；标准：≥ {RULES['limit_ups_10d']} 天）")
    mc = basic.get("free_mcap_yi")
    add("盘子小", None if not mc else mc < RULES["small_mcap_yi"], "没有取到流通市值" if not mc else f"流通市值 {mc:.1f} 亿元（标准：< {RULES['small_mcap_yi']:.0f} 亿）")
    to = basic.get("turnover_pct")
    vr = round(bars[-1]["v"] / (sum(b["v"] for b in bars[-21:-1]) / 20), 2) if n >= 21 and sum(b["v"] for b in bars[-21:-1]) > 0 else None
    if to is None and vr is None:
        add("成交异常放大", None, "没有取到换手率和足够的日 K 线")
    else:
        add("成交异常放大", bool((to and to >= RULES["turnover"]) or (vr and vr >= RULES["vol_ratio"])),
            "；".join(x for x in (f"最近一个交易日换手率 {to:.2f}%" if to else "", f"成交量是前 20 天均量的 {vr:.2f} 倍" if vr else "") if x)
            + f"（标准：换手 ≥ {RULES['turnover']:.0f}% 或 量 ≥ {RULES['vol_ratio']:.0f} 倍）")
    pe = basic.get("pe_ttm")
    add("公司在亏钱", None if pe is None else pe < 0, "没有取到市盈率" if pe is None else f"市盈率（TTM）{pe:.2f}" + ("，负数表示最近四个季度合计亏损" if pe < 0 else ""))
    risky = "ST" in basic["name"].upper() or "退" in basic["name"]
    add("被交易所标了风险警示", risky, f"股票名称是「{basic['name']}」" + ("，带 ST 或「退」字" if risky else "，不带 ST 或「退」字"))
    add("频繁上龙虎榜", None if lhb_days is None else lhb_days >= RULES["lhb_30d"],
        "龙虎榜数据没取到" if lhb_days is None else f"近 30 天有 {lhb_days} 天上了龙虎榜（标准：≥ {RULES['lhb_30d']} 天）")

    hw = heard_hits(heard)
    hits = sum(1 for s in sig if s["result"] == "符合")
    unknown = sum(1 for s in sig if s["result"] == "查不了")
    words = len(hw["source"]) + len(hw["promise"])
    score = hits + (1 if hw["source"] else 0) + (2 if hw["promise"] else 0)
    level = "重合得多" if score >= 4 else "有一些重合" if score >= 2 else "重合得少"
    return {
        "code": code, "name": basic["name"], "as_of": bars[-1]["d"] if bars else today.isoformat(),
        "overlap_level": level, "data_features_matched": hits, "data_features_unknown": unknown, "data_features_total": len(sig),
        "features": sig,
        "words_in_how_you_heard": hw if words else None,
        "cannot_check_here": CANNOT_CHECK,
        "note": "这是把这只股票和「被集中炒作、拉高出货的股票」常见特征逐条对照的结果，只说明重合了几条。"
                "重合得多不等于一定是骗局（正常的热门股也会符合好几条），重合得少也不等于安全。"
                "cannot_check_here 里的几条这里查不了，要用户自己留意，回答时要原样提醒。"
                "如果 words_in_how_you_heard 不为空：消息来自群、老师、陌生人，或者对方许诺稳赚、内幕，这本身就是最值得警惕的一条，要明确告诉用户。"
                "不要说这只股票能不能买。",
    }


def check(code: str, heard: str = "", today: date | None = None) -> dict[str, Any]:
    pre = market_prefix(code)
    if pre is None:
        raise QuoteError("只支持 6 位数字的 A 股代码")
    sym = pre + code
    basic = _cached("b:" + code, lambda: parse_basic(_http_get(f"https://qt.gtimg.cn/q={sym}", UA, "gbk")))
    bars = _cached("d:" + code, lambda: parse_daily(_http_get(f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,40,qfq", UA, "utf-8"), sym))
    today = today or date.today()
    try:
        rec = lhb.get_lhb(code).get("recent_records") or []
        since = (today - timedelta(days=30)).isoformat()
        lhb_days: int | None = len({r["date"] for r in rec if r["date"] >= since})
    except QuoteError:
        lhb_days = None
    return evaluate(code, basic, bars, lhb_days, heard[:500], today)
