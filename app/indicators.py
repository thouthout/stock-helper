"""MACD / 布林带 / KDJ 的 Python 版，给 AI 助手的工具用。纯函数。

公式和页面上的 static/indicators.js 逐条一致（tests/test_indicators_py.py 拿同一批 K 线让两边各算一遍、逐个数比对）：
  MACD(12,26,9)：EMA 首值取第一根收盘；柱 = 2 × (DIF − DEA)
  BOLL(20,2)   ：中轨 = 20 根收盘均值，上下轨 = 中轨 ± 2 × 总体标准差；前 19 根没有值
  KDJ(9,3,3)   ：RSV = (收 − 9 根最低) / (9 根最高 − 最低) × 100；K、D 初值 50；J = 3K − 2D
改公式要两边一起改。
"""
from __future__ import annotations

from math import sqrt
from typing import Any

Bar = dict[str, Any]          # {"t": "2026-11-26 11:25", "o":, "h":, "l":, "c":, "v":}


def ema(a: list[float], n: int) -> list[float]:
    k, out, prev = 2 / (n + 1), [], None
    for x in a:
        prev = x if prev is None else x * k + prev * (1 - k)
        out.append(prev)
    return out


def macd(c: list[float]) -> dict[str, list[float]]:
    e12, e26 = ema(c, 12), ema(c, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = ema(dif, 9)
    return {"dif": dif, "dea": dea, "hist": [2 * (d - e) for d, e in zip(dif, dea)]}


def boll(c: list[float], n: int = 20, k: float = 2) -> dict[str, list[float | None]]:
    mid: list[float | None] = []
    up: list[float | None] = []
    low: list[float | None] = []
    for i in range(len(c)):
        if i < n - 1:
            mid.append(None); up.append(None); low.append(None)
            continue
        w = c[i - n + 1:i + 1]
        m = sum(w) / n
        sd = sqrt(sum((x - m) * (x - m) for x in w) / n)
        mid.append(m); up.append(m + k * sd); low.append(m - k * sd)
    return {"mid": mid, "up": up, "low": low}


def kdj(bars: list[Bar], n: int = 9) -> dict[str, list[float]]:
    K: list[float] = []
    D: list[float] = []
    J: list[float] = []
    k = d = 50.0
    for i in range(len(bars)):
        w = bars[max(0, i - n + 1):i + 1]
        hi, lo = max(b["h"] for b in w), min(b["l"] for b in w)
        rsv = (bars[i]["c"] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        k = (2 * k + rsv) / 3
        d = (2 * d + k) / 3
        K.append(k); D.append(d); J.append(3 * k - 2 * d)
    return {"k": K, "d": D, "j": J}


def compute(bars: list[Bar]) -> dict[str, Any]:
    c = [b["c"] for b in bars]
    return {"macd": macd(c), "boll": boll(c), "kdj": kdj(bars)}


def _r(v: float | None, nd: int = 3) -> float | None:
    return None if v is None else round(v, nd)


def snapshot(bars: list[Bar], tail: int = 6) -> dict[str, Any]:
    """最近几根 K 线上的指标值，整理成给模型看的小表：只有数字，不下结论。
    每根：时间、开高低收量、布林三轨、收盘在布林带里的位置（0 = 下轨，1 = 上轨）、DIF / DEA / 柱、K / D / J。"""
    ind = compute(bars)
    m, b, k = ind["macd"], ind["boll"], ind["kdj"]
    rows = []
    for i in range(max(0, len(bars) - tail), len(bars)):
        x, up, low = bars[i], b["up"][i], b["low"][i]
        pos = (x["c"] - low) / (up - low) if up is not None and low is not None and up > low else None
        rows.append({"time": x["t"], "open": x["o"], "high": x["h"], "low": x["l"], "close": x["c"], "volume_lots": x["v"],
                     "boll_up": _r(up), "boll_mid": _r(b["mid"][i]), "boll_low": _r(low), "boll_pos": _r(pos, 2),
                     "dif": _r(m["dif"][i]), "dea": _r(m["dea"][i]), "macd_hist": _r(m["hist"][i]),
                     "k": _r(k["k"][i], 1), "d": _r(k["d"][i], 1), "j": _r(k["j"][i], 1)})
    return {"bars_used": len(bars), "enough_history": len(bars) >= 35, "recent": rows}
