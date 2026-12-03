"""历史相似情形统计 · 第一步：一次性回测。布林带、MACD、KDJ、量比这几类条件出现之后，接下来几天的涨跌和平时有没有区别。

    python research/fetch_daily.py          # 先下载数据
    python research/similar_backtest.py     # 再跑这个，结果打印出来，同时存到 research/data/result.csv

怎么算的（每一条都是为了不骗自己）：
  - 条件在第 T 天收盘后才知道，所以按「第 T+1 天开盘价买入」算，持有到第 T+N 天收盘。第 T+1 天一字涨停（买不进）的不算。
  - 指标参数和页面上一样：布林带(20,2)、MACD(12,26,9)、KDJ(9,3,3)；量比用日线近似 = 当天成交量 ÷ 前 5 天平均成交量。
  - 停牌的天去掉；ST 的不算；上市不满 60 个交易日的不算（指标还没稳定）。
  - 「超额」= 这只股票的收益 − 当天所有股票同样算法的平均收益。大盘好的时候什么条件看着都赚钱，减掉它才是条件本身的作用。
  - t 值按「天」算而不是按「次」算：同一天触发的几百只股票是一起涨跌的，不能当成几百个独立样本；持有期重叠带来的自相关用 Newey-West 修正。
  - 样本内 = 前四年，样本外 = 最近一年。只在样本内看着有效、样本外消失的，就是凑出来的。
  - 一共检验了几十个条件 × 4 个持有期，纯靠运气也会有几个 |t| > 2。所以 |t| 要大于 3、而且样本外方向一致，才算数。
  - 没扣交易成本。一买一卖的佣金、印花税加滑点大约 0.15% ~ 0.3%，超额收益比这个小的没有实际意义。
"""
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).parent / "data"
FROM, SPLIT = "2021-12-03", "2025-12-01"
HORIZONS = (1, 3, 5, 10)
WARMUP = 60


def indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df[(df.tradestatus == 1) & (df.volume > 0) & (df.close > 0)].reset_index(drop=True)
    if len(df) < WARMUP + 30:
        return df.iloc[0:0]
    c, h, low, v, o = df.close.astype("float64"), df.high.astype("float64"), df.low.astype("float64"), df.volume.astype("float64"), df.open.astype("float64")
    mid, sd = c.rolling(20).mean(), c.rolling(20).std(ddof=0)
    up, lo = mid + 2 * sd, mid - 2 * sd
    dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = dif - dea
    llv, hhv = low.rolling(9).min(), h.rolling(9).max()
    rsv = ((c - llv) / (hhv - llv).replace(0, np.nan) * 100).fillna(50)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d
    vr = v / v.shift(1).rolling(5).mean()
    pct = c / c.shift(1) - 1
    gold, dead = (hist > 0) & (hist.shift(1) <= 0), (hist < 0) & (hist.shift(1) >= 0)
    kd_up, kd_dn = (k > d) & (k.shift(1) <= d.shift(1)), (k < d) & (k.shift(1) >= d.shift(1))
    out = pd.DataFrame({"date": df.date})
    C = {
        "布林｜收盘跌破下轨": c < lo,
        "布林｜盘中碰下轨、收回轨内": (low <= lo) & (c >= lo),
        "布林｜昨天在下轨下、今天收回": (c.shift(1) < lo.shift(1)) & (c >= lo),
        "布林｜收盘突破上轨": c > up,
        "MACD｜金叉": gold,
        "MACD｜零轴下金叉": gold & (dif < 0),
        "MACD｜零轴上金叉": gold & (dif > 0),
        "MACD｜死叉": dead,
        "MACD｜零轴上死叉": dead & (dif > 0),
        "MACD｜零轴下死叉": dead & (dif < 0),
        "KDJ｜J < 0": j < 0,
        "KDJ｜J > 100": j > 100,
        "KDJ｜低位金叉（D < 20）": kd_up & (d < 20),
        "KDJ｜高位死叉（D > 80）": kd_dn & (d > 80),
        "量比｜> 2 且上涨": (vr > 2) & (pct > 0),
        "量比｜> 2 且下跌": (vr > 2) & (pct < 0),
        "量比｜> 3": vr > 3,
        "量比｜< 0.5 且下跌": (vr < 0.5) & (pct < 0),
        "量比｜< 0.5 且上涨": (vr < 0.5) & (pct > 0),
        "组合｜跌破下轨 + J < 0": (c < lo) & (j < 0),
        "组合｜跌破下轨 + 量比 > 2": (c < lo) & (vr > 2),
        "组合｜跌破下轨 + 量比 < 0.7": (c < lo) & (vr < 0.7),
        "组合｜零轴下金叉 + 量比 > 1.5": gold & (dif < 0) & (vr > 1.5),
        "组合｜KDJ 低位金叉 + MACD 柱在缩短": kd_up & (d < 20) & (hist > hist.shift(1)),
        "组合｜突破上轨 + 量比 > 2": (c > up) & (vr > 2),
        "组合｜突破上轨 + J > 100": (c > up) & (j > 100),
    }
    for name, s in C.items():
        out[name] = s.fillna(False).to_numpy()
    entry = o.shift(-1)
    locked = (h.shift(-1) == low.shift(-1)) & (c.shift(-1) > c * 1.04)              # 第二天一字涨停：买不进
    for n in HORIZONS:
        out[f"f{n}"] = (c.shift(-n) / entry - 1).where(~locked).astype("float32")
    ok = (np.arange(len(df)) >= WARMUP) & (df.isST.to_numpy() != 1) & (df.date.to_numpy() >= FROM)
    return out[ok]


def nw_t(e: np.ndarray, lag: int) -> float:
    """按天的超额收益序列的 t 值，Newey-West 修正持有期重叠带来的自相关。"""
    n = len(e)
    if n < 30:
        return float("nan")
    x = e - e.mean()
    var = (x @ x) / n
    for k in range(1, min(lag, n - 1) + 1):
        var += 2 * (1 - k / (lag + 1)) * (x[k:] @ x[:-k]) / n
    return float(e.mean() / np.sqrt(var / n)) if var > 0 else float("nan")


def main():
    raw = pickle.loads((DATA / "daily.pkl").read_bytes())
    parts = []
    for code, df in raw.items():
        if len(df):
            p = indicators(df)
            if len(p):
                p.insert(0, "code", code)
                parts.append(p)
    A = pd.concat(parts, ignore_index=True)
    conds = [c for c in A.columns if "｜" in c]
    print(f"股票 {A.code.nunique()} 只（下载了 {len(raw)} 只），{A.date.min()} ~ {A.date.max()}，共 {len(A):,} 个「股票·天」，{A.date.nunique()} 个交易日\n")
    rows = []
    for n in HORIZONS:
        f = f"f{n}"
        V = A[A[f].notna()]
        mkt = V.groupby("date")[f].mean()
        ex = V[f] - V.date.map(mkt)
        rows.append({"条件": "基准｜所有股票所有天", "持有天数": n, "次数": len(V), "天数": len(mkt), "上涨占比%": (V[f] > 0).mean() * 100, "平均收益%": V[f].mean() * 100, "中位数%": V[f].median() * 100})
        for cname in conds:
            m = V[cname].to_numpy()
            if m.sum() < 200:
                continue
            ev, eex = V[m], ex[m]
            daily = eex.groupby(ev.date).mean().sort_index()
            is_, oos = daily[daily.index < SPLIT], daily[daily.index >= SPLIT]
            yr = daily.groupby(daily.index.str[:4]).mean()
            rows.append({"条件": cname, "持有天数": n, "次数": int(m.sum()), "天数": len(daily), "上涨占比%": (ev[f] > 0).mean() * 100, "平均收益%": ev[f].mean() * 100, "中位数%": ev[f].median() * 100,
                         "跑赢当天平均的占比%": (eex > 0).mean() * 100, "超额%": daily.mean() * 100, "t": nw_t(daily.to_numpy(), n - 1),
                         "样本内超额%": is_.mean() * 100, "样本内t": nw_t(is_.to_numpy(), n - 1), "样本外超额%": oos.mean() * 100, "样本外t": nw_t(oos.to_numpy(), n - 1),
                         "超额为正的年数": f"{int((yr > 0).sum())}/{len(yr)}"})
    R = pd.DataFrame(rows)
    R.to_csv(DATA / "result.csv", index=False)
    pd.set_option("display.width", 250, "display.max_rows", 500, "display.float_format", lambda x: f"{x:.2f}", "display.unicode.east_asian_width", True)
    for n in HORIZONS:
        print(f"===== 第 T+1 天开盘买入，持有到第 T+{n} 天收盘 =====")
        print(R[R["持有天数"] == n].drop(columns=["持有天数"]).to_string(index=False), "\n")


if __name__ == "__main__":
    sys.exit(main())
