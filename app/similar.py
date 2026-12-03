"""历史相似情形统计：这只股票最近一个完整交易日满足了哪些条件（布林带、MACD、KDJ、量比），以及回测里这些条件出现之后几天的涨跌和平时比怎么样。

它不是预测。统计表（app/data/similar_stats.json）来自一次性回测（research/similar_backtest.py）：
  1500 只随机抽样的股票（含已退市的）、5 年日 K、162 万个样本；条件当天收盘后才知道，所以按第二天开盘买入算；
  每个条件都和「同一天所有股票的平均」比（超额），显著性按天算，前四年是样本内、最近一年是样本外。
回测的结论是：这些条件大多数和平时没有区别。所以这个功能的用处主要是提醒「这个信号历史上并没有用」，而不是告诉人会涨还是会跌。

这里只做一件事：用和回测完全一样的定义，判断这只股票最近一个完整交易日满足哪几条，再把统计表里对应的行原样给出去。
  - 盘中不用今天的 K 线：收盘前价格和成交量都没定（尤其量比，上午的成交量只有全天的一小部分），所以用上一个交易日的。
  - 统计只用了股票，ETF 不适用；上市不满 60 个交易日的不算。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import indicators, klines, quotes
from .quotes import QuoteError, market_prefix

STATS = json.loads((Path(__file__).parent / "data" / "similar_stats.json").read_text(encoding="utf-8"))
MIN_BARS = 60


def flags(bars: list[dict[str, Any]]) -> dict[str, bool]:
    """最后一根日 K 满足哪些条件。定义和 research/similar_backtest.py 里逐条对应，名字也一样。"""
    i = len(bars) - 1
    c = [b["c"] for b in bars]
    ind = indicators.compute(bars)
    up, lo = ind["boll"]["up"], ind["boll"]["low"]
    dif, hist = ind["macd"]["dif"], ind["macd"]["hist"]
    k, d, j = ind["kdj"]["k"], ind["kdj"]["d"], ind["kdj"]["j"]
    prev5 = [b["v"] for b in bars[i - 5:i]]
    vr = bars[i]["v"] / (sum(prev5) / 5) if len(prev5) == 5 and sum(prev5) > 0 else None
    pct = c[i] / c[i - 1] - 1
    gold, dead = hist[i] > 0 and hist[i - 1] <= 0, hist[i] < 0 and hist[i - 1] >= 0
    kd_up, kd_dn = k[i] > d[i] and k[i - 1] <= d[i - 1], k[i] < d[i] and k[i - 1] >= d[i - 1]
    below, above = c[i] < lo[i], c[i] > up[i]
    big = lambda x: vr is not None and vr > x          # noqa: E731
    small = lambda x: vr is not None and vr < x        # noqa: E731
    return {
        "布林｜收盘跌破下轨": below,
        "布林｜盘中碰下轨、收回轨内": bars[i]["l"] <= lo[i] and c[i] >= lo[i],
        "布林｜昨天在下轨下、今天收回": lo[i - 1] is not None and c[i - 1] < lo[i - 1] and c[i] >= lo[i],
        "布林｜收盘突破上轨": above,
        "MACD｜金叉": gold,
        "MACD｜零轴下金叉": gold and dif[i] < 0,
        "MACD｜零轴上金叉": gold and dif[i] > 0,
        "MACD｜死叉": dead,
        "MACD｜零轴上死叉": dead and dif[i] > 0,
        "MACD｜零轴下死叉": dead and dif[i] < 0,
        "KDJ｜J < 0": j[i] < 0,
        "KDJ｜J > 100": j[i] > 100,
        "KDJ｜低位金叉（D < 20）": kd_up and d[i] < 20,
        "KDJ｜高位死叉（D > 80）": kd_dn and d[i] > 80,
        "量比｜> 2 且上涨": big(2) and pct > 0,
        "量比｜> 2 且下跌": big(2) and pct < 0,
        "量比｜> 3": big(3),
        "量比｜< 0.5 且下跌": small(0.5) and pct < 0,
        "量比｜< 0.5 且上涨": small(0.5) and pct > 0,
        "组合｜跌破下轨 + J < 0": below and j[i] < 0,
        "组合｜跌破下轨 + 量比 > 2": below and big(2),
        "组合｜跌破下轨 + 量比 < 0.7": below and small(0.7),
        "组合｜零轴下金叉 + 量比 > 1.5": gold and dif[i] < 0 and big(1.5),
        "组合｜KDJ 低位金叉 + MACD 柱在缩短": kd_up and d[i] < 20 and hist[i] > hist[i - 1],
        "组合｜突破上轨 + 量比 > 2": above and big(2),
        "组合｜突破上轨 + J > 100": above and j[i] > 100,
    }


def get(code: str) -> dict[str, Any]:
    if market_prefix(code) is None:
        raise QuoteError("只支持 6 位数字的 A 股代码")
    if code[0] in "15":
        raise QuoteError("这份统计只用了股票的数据，ETF 不适用", not_found=True)
    bars = list(klines.get_kline(code, "day")["bars"])
    try:
        q = quotes.get_quote(code)
        if bars and not q.get("closed") and bars[-1]["t"] == q.get("quote_date"):
            bars.pop()                                    # 今天还没收盘：用上一个完整的交易日
    except QuoteError:
        pass                                              # 取不到实时行情就按 K 线原样算（最后一根可能是没走完的）
    if len(bars) < MIN_BARS:
        raise QuoteError("上市不满 60 个交易日，指标还不稳定，不做统计", not_found=True)
    on = flags(bars)
    recent = []                                           # 最近 10 个交易日里哪天满足过哪些（今天这天不重复列）
    for n in range(len(bars) - 1, max(len(bars) - 11, MIN_BARS), -1):
        names = [k for k, v in flags(bars[:n]).items() if v]
        if names:
            recent.append({"date": bars[n - 1]["t"], "names": names})
    conds = [{**c, "active": bool(on.get(c["name"]))} for c in STATS["conditions"]]
    return {"code": code, "as_of": bars[-1]["t"], "active_count": sum(1 for c in conds if c["active"]), "conditions": conds, "recent": recent,
            "baseline": STATS["baseline"], "main_horizon": STATS["main_horizon"], "sample": STATS["sample"], "method": STATS["method"], "stats_as_of": STATS["as_of"]}
