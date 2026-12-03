"""把回测结果（research/data/result.csv）整理成页面用的统计表 app/data/similar_stats.json。

    python research/export_stats.py

每个条件的「结论」按固定规则生成，不靠人写，免得越写越乐观：
  看持有 5 天的超额（相对当天所有股票的平均）。|t| < 3：和平时没有区别。
  |t| ≥ 3：再看最近一年（样本外）——方向相同且 |t| ≥ 2 才说「最近一年也是」，否则说「最近一年已经不明显」。
"""
import csv
import json
import math
from pathlib import Path

ROOT = Path(__file__).parent
MAIN = 5


def num(v, nd=2):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else round(x, nd)


def verdict(r):
    ex, t, oos, oos_t = r["excess"], r["t"], r["oos_excess"], r["oos_t"]
    if t is None or abs(t) < 3:
        return "none", "和同一天的其他股票相比，没有区别"
    word = "跑输" if ex < 0 else "跑赢"
    if oos is not None and oos * ex > 0 and oos_t is not None and abs(oos_t) >= 2:
        return ("down" if ex < 0 else "up"), f"之后 {MAIN} 天平均{word}同一天的其他股票 {abs(ex):.2f} 个百分点，最近一年也是"
    return "faded", f"前四年之后 {MAIN} 天平均{word} {abs(r['is_excess']):.2f} 个百分点，最近一年已经不明显（{oos:+.2f}）"


def main():
    rows = list(csv.DictReader((ROOT / "data" / "result.csv").open(encoding="utf-8")))
    base, conds = {}, {}
    for r in rows:
        n = int(r["持有天数"])
        item = {"n": int(r["次数"]), "up_pct": num(r["上涨占比%"], 1), "mean": num(r["平均收益%"]), "median": num(r["中位数%"])}
        if r["条件"].startswith("基准"):
            base[n] = item
            continue
        item.update({"excess": num(r["超额%"]), "t": num(r["t"], 1), "is_excess": num(r["样本内超额%"]), "oos_excess": num(r["样本外超额%"]), "oos_t": num(r["样本外t"], 1),
                     "years_positive": r["超额为正的年数"]})
        conds.setdefault(r["条件"], {})[n] = item
    out = []
    for name, hs in conds.items():
        kind, text = verdict(hs[MAIN])
        out.append({"name": name, "group": name.split("｜")[0], "label": name.split("｜")[1], "verdict": kind, "verdict_text": text, "horizons": hs})
    doc = {"_about": "由 research/similar_backtest.py 回测、research/export_stats.py 整理生成，不要手改",
           "sample": "从沪深 5738 只股票（含已退市的）里随机抽 1500 只，2021-12-03 ~ 2026-12-02 的前复权日 K；不含 ST 和上市不满 60 个交易日的",
           "method": "条件在当天收盘后才知道，按第二天开盘价买入、持有到第 N 天收盘算；第二天一字涨停买不进的不算；没扣交易成本",
           "as_of": "2026-12-02", "main_horizon": MAIN, "baseline": base, "conditions": out}
    p = ROOT.parent / "app" / "data" / "similar_stats.json"
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for c in out:
        print(c["verdict"].ljust(6), c["name"], "｜", c["verdict_text"])


if __name__ == "__main__":
    main()
