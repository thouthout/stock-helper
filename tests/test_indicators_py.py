"""Python 版指标（app/indicators.py）必须和页面上的 static/indicators.js 算出一样的数：同一批 K 线两边各算一遍，逐个比对。"""
import json
import math
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from app import indicators

ROOT = Path(__file__).resolve().parent.parent


def make_bars(n=120, seed=7):
    rnd, p, out = random.Random(seed), 22.0, []
    for i in range(n):
        o = p
        c = round(max(1.0, o + rnd.uniform(-0.25, 0.25)), 2)
        h, low = round(max(o, c) + rnd.uniform(0, 0.1), 2), round(min(o, c) - rnd.uniform(0, 0.1), 2)
        out.append({"t": f"2026-11-{20 + i // 48:02d} {9 + i % 48 // 12:02d}:{i % 12 * 5:02d}", "o": o, "h": h, "l": low, "c": c, "v": rnd.randint(100, 9000)})
        p = c
    return out


def close(a, b):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 来跑页面上的 indicators.js")
def test_python_indicators_match_the_page_script_number_for_number():
    bars = make_bars()
    js = "const I=require(%s);const b=JSON.parse(require('fs').readFileSync(0,'utf8'));process.stdout.write(JSON.stringify(I.compute(b)))" % json.dumps(str(ROOT / "static" / "indicators.js"))
    out = json.loads(subprocess.run(["node", "-e", js], input=json.dumps(bars), capture_output=True, text=True, check=True).stdout)
    py = indicators.compute(bars)
    for group, keys in (("macd", ("dif", "dea", "hist")), ("boll", ("mid", "up", "low")), ("kdj", ("k", "d", "j"))):
        for key in keys:
            a, b = py[group][key], out[group][key]
            assert len(a) == len(b) == len(bars)
            bad = [i for i in range(len(a)) if not close(a[i], b[i])]
            assert not bad, f"{group}.{key} 在第 {bad[0]} 根不一样：py={a[bad[0]]} js={b[bad[0]]}"


def test_flat_range_and_short_history_do_not_break():
    flat = [{"t": f"2026-11-27 09:{30 + i:02d}", "o": 10, "h": 10, "l": 10, "c": 10, "v": 1} for i in range(5)]
    ind = indicators.compute(flat)
    assert ind["kdj"]["k"][-1] == 50 and ind["boll"]["mid"] == [None] * 5 and ind["macd"]["hist"][-1] == 0
    snap = indicators.snapshot(flat)
    assert snap["enough_history"] is False and snap["recent"][-1]["boll_pos"] is None and len(snap["recent"]) == 5
    assert indicators.snapshot([]) == {"bars_used": 0, "enough_history": False, "recent": []}


def test_snapshot_gives_the_last_bars_with_position_inside_the_band():
    bars = make_bars(60)
    snap = indicators.snapshot(bars, tail=3)
    last = snap["recent"][-1]
    assert [r["time"] for r in snap["recent"]] == [b["t"] for b in bars[-3:]] and snap["enough_history"]
    assert last["close"] == bars[-1]["c"] and last["boll_low"] < last["boll_mid"] < last["boll_up"]
    assert last["boll_pos"] == round((last["close"] - indicators.boll([b["c"] for b in bars])["low"][-1]) / (indicators.boll([b["c"] for b in bars])["up"][-1] - indicators.boll([b["c"] for b in bars])["low"][-1]), 2)
