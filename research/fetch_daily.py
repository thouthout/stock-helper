"""下载回测用的日 K（前复权）。数据来自 baostock（免费的公开数据服务，包含已经退市的股票）。

    python research/fetch_daily.py [抽多少只，默认 1500]

股票池 = 五年前那天在交易的股票 ∪ 现在在交易的股票（沪深主板、创业板、科创板），所以中途退市的也在里面，不会只统计"活下来的"。
从里面按固定的随机种子抽样，逐只下载，存到 research/data/daily.pkl；中途断了可以接着下。
需要 baostock 和 pandas（不在本项目的依赖里，回测是一次性的研究）。
"""
import pickle
import random
import sys
import time
from pathlib import Path

import baostock as bs
import pandas as pd

START, END, POOL_DAY = "2021-06-01", "2026-12-02", "2021-12-03"      # 多取半年给指标预热
OUT = Path(__file__).parent / "data" / "daily.pkl"
FIELDS = "date,open,high,low,close,volume,turn,tradestatus,pctChg,isST"


def all_stocks(day):
    rs, out = bs.query_all_stock(day=day), set()
    while rs.next():
        c = rs.get_row_data()[0]
        if c[:4] in ("sh.6", "sz.0", "sz.3"):
            out.add(c)
    return out


def main(n):
    bs.login()
    pool = sorted(all_stocks(POOL_DAY) | all_stocks(END))
    random.Random(20261203).shuffle(pool)
    want = pool[:n]
    data = pickle.loads(OUT.read_bytes()) if OUT.exists() else {}
    t0 = time.time()
    for i, code in enumerate(want):
        if code in data:
            continue
        for attempt in range(3):
            rs = bs.query_history_k_data_plus(code, FIELDS, start_date=START, end_date=END, frequency="d", adjustflag="2")
            rows = []
            while rs.error_code == "0" and rs.next():
                rows.append(rs.get_row_data())
            if rs.error_code == "0":
                break
            time.sleep(2); bs.login()
        df = pd.DataFrame(rows, columns=FIELDS.split(","))
        for c in FIELDS.split(",")[1:]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        data[code] = df.astype({c: "float32" for c in ("open", "high", "low", "close", "turn", "pctChg")})
        if (i + 1) % 50 == 0:
            OUT.write_bytes(pickle.dumps(data))
            print(f"{i + 1}/{len(want)}  {time.time() - t0:.0f}s", flush=True)
    OUT.write_bytes(pickle.dumps(data))
    print("done", len(data), "只，共", sum(len(d) for d in data.values()), "行", flush=True)
    bs.logout()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 1500)
