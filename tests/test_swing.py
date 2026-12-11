"""短线筛选：每条规则的判定、盘中折算、排行解析、后台扫描和缓存、接口、页面。上游全部打桩，不访问网络。"""
import json
import time
from datetime import date, datetime, timedelta

import pytest

from app import swing
from app.quotes import QuoteError
from conftest import CODE_A
from test_auth import anon

CN = swing.CN


def bar(t, o, h, low, c, v=1000.0):
    return {"t": "2026-%02d-%02d" % (1 + t // 28, 1 + t % 28), "o": o, "h": h, "l": low, "c": c, "v": v}


def flat(n=40, price=10.0):
    return [bar(i, price, price + 0.2, price - 0.2, price) for i in range(n)]


def keys(a):
    return [s["key"] for s in a["signals"]]


@pytest.fixture(autouse=True)
def swing_state():          # 不能叫 clean：会盖掉 conftest 里同名的那个（它负责登录白名单）
    from app import main

    swing._state.update(running=False, result=None, done=0, total=0, error=None, last_start=0.0)
    swing._hist.clear(); swing._url_fail.clear(); swing._next_at[0] = 0.0
    main._quote_hits.clear()
    yield
    for _ in range(100):                      # 等后台线程收尾，别串到下一个测试
        if not swing._state["running"]:
            break
        time.sleep(0.01)


def test_breakout_needs_new_high_a_rising_candle_and_volume():
    base = flat()
    hit = swing.analyze(base + [bar(40, 10.1, 10.9, 10.0, 10.8, 2000)])
    assert keys(hit) == ["breakout"] and hit["signals"][0]["level"] == 10.2 and hit["signals"][0]["side"] == "buy" and hit["vol_ratio"] == 2.0
    assert "breakout" not in keys(swing.analyze(base + [bar(40, 10.1, 10.9, 10.0, 10.8, 1400)]))      # 量不到 1.5 倍
    assert "breakout" not in keys(swing.analyze(base + [bar(40, 10.9, 10.95, 10.0, 10.8, 2000)]))     # 收阴
    assert "breakout" not in keys(swing.analyze(base + [bar(40, 10.0, 10.3, 10.0, 10.15, 2000)]))     # 没站上前高
    wide = [bar(i, 10, 14 if i == 25 else 10.2, 9.8, 10) for i in range(40)]                          # 前 20 天振幅太大：不算箱体
    assert "breakout" not in keys(swing.analyze(wide + [bar(40, 13, 15, 13, 14.5, 5000)]))


def test_intraday_volume_is_scaled_to_a_full_day_and_skipped_in_the_first_minutes():
    day = flat() + [bar(40, 10.1, 10.9, 10.0, 10.8, 1000)]                                             # 半天成交了平时一天的量
    assert "breakout" not in keys(swing.analyze(day)) and "breakout" in keys(swing.analyze(day, 0.5))
    early = swing.analyze(day, None)
    assert "breakout" not in keys(early) and early["vol_ratio"] is None


def test_retest_is_the_day_after_a_breakout_on_lower_volume_holding_the_level():
    b = flat() + [bar(40, 10.1, 10.9, 10.0, 10.8, 2000)]
    assert "retest" in keys(swing.analyze(b + [bar(41, 10.7, 10.8, 10.3, 10.6, 1500)]))
    assert "retest" not in keys(swing.analyze(b + [bar(41, 10.7, 10.8, 10.1, 10.6, 1500)]))            # 跌回突破位下面
    assert "retest" not in keys(swing.analyze(b + [bar(41, 10.7, 10.8, 10.3, 10.6, 2500)]))            # 没缩量


def test_pullback_is_a_low_volume_dip_to_a_moving_average_in_an_uptrend():
    up = [bar(i, 10 + 0.1 * i, 10.1 + 0.1 * i, 9.95 + 0.1 * i, 10 + 0.1 * i) for i in range(40)]       # 一路涨到 13.9
    dip = up + [bar(40, 13.9, 13.9, 13.7, 13.75, 600), bar(41, 13.75, 13.78, 13.5, 13.6, 400)]
    a = swing.analyze(dip)
    s = [x for x in a["signals"] if x["key"] == "pullback"][0]
    assert "10 日线" in s["detail"] and "连跌 2 天" in s["detail"] and s["side"] == "buy"
    assert "pullback" not in keys(swing.analyze(up + [bar(40, 13.9, 13.9, 13.7, 13.75, 600), bar(41, 13.75, 13.78, 13.5, 13.6, 1500)]))   # 没缩量
    assert "pullback" not in keys(swing.analyze(up + [bar(40, 13.9, 13.9, 12.0, 13.75, 600), bar(41, 13.0, 13.0, 12.0, 12.2, 400)]))     # 跌破了均线
    down = [bar(i, 14 - 0.1 * i, 14.1 - 0.1 * i, 13.9 - 0.1 * i, 14 - 0.1 * i, 1000 if i < 39 else 300) for i in range(41)]
    assert "pullback" not in keys(swing.analyze(down))                                                # 下降趋势里的缩量下跌不算


def test_exit_signals_stall_below_ma5_flat_and_stop_loss():
    rise = flat(34)
    p = 10.0
    for i in range(34, 40):
        rise.append(bar(i, p, p * 1.035, p, p * 1.03))
        p *= 1.03
    stall = swing.analyze(rise + [bar(40, p, p * 1.08, p * 0.995, p * 1.01, 5000)])
    assert "stall" in keys(stall) and [s for s in stall["signals"] if s["key"] == "stall"][0]["side"] == "sell"
    assert "stall" not in keys(swing.analyze(rise + [bar(40, p, p * 1.08, p, p * 1.075, 5000)]))        # 收在高位，没有长上影
    assert "stall" in keys(swing.analyze(rise + [bar(40, p, p * 1.08, p * 0.995, p * 1.01, 900)], turnover=25.0))   # 量不是最大，但换手率 ≥ 20%

    up = [bar(i, 10 + 0.1 * i, 10.1 + 0.1 * i, 9.95 + 0.1 * i, 10 + 0.1 * i) for i in range(40)]
    assert "below_ma5" in keys(swing.analyze(up + [bar(40, 13.9, 13.9, 13.3, 13.4)]))
    assert "below_ma5" not in keys(swing.analyze(up + [bar(40, 13.9, 14.1, 13.9, 14.0)]))
    assert "收盘才算数" in [s for s in swing.analyze(up + [bar(40, 13.9, 13.9, 13.3, 13.4)], 0.5)["signals"] if s["key"] == "below_ma5"][0]["detail"]

    quiet = flat(37) + [bar(37 + k, 10, 10.1, 9.9, 10.02, 800) for k in range(3)]
    assert "flat" in keys(swing.analyze(quiet))
    assert "flat" not in keys(swing.analyze(flat(37) + [bar(37 + k, 10, 10.1, 9.9, 10.02, 1500) for k in range(3)]))   # 放量了

    held = swing.analyze(flat(), cost=10.6)
    assert held["pnl_pct"] == -5.66 and "stop" in keys(held)
    force = {x["key"]: x.get("force") for x in held["signals"]}
    assert "无条件离场" in force["stop"] and set(swing.FORCE) == {"stop", "stall", "below_ma5", "flat"}       # 离场信号带上文章的力度用词
    assert all("force" not in x for x in swing.analyze(flat())["signals"] if x["side"] == "buy")
    assert "stop" not in keys(swing.analyze(flat(), cost=10.4)) and swing.analyze(flat())["pnl_pct"] is None


def test_state_tags_and_too_few_bars():
    up = [bar(i, 10 + 0.1 * i, 10.1 + 0.1 * i, 9.95 + 0.1 * i, 10 + 0.1 * i) for i in range(40)]
    a = swing.analyze(up, turnover=8.0)
    assert a["bull"] and a["active"] and a["above_ma5"] and a["ma5"] > a["ma10"] > a["ma20"]
    b = swing.analyze(flat(), turnover=30.0)
    assert not b["bull"] and not b["active"]
    assert swing.analyze(flat(29)) is None


def test_checklist_of_the_articles_entry_prerequisites():
    """文章对进场提的四条前提逐条核对；齐不齐只是对照结果。"""
    up = [bar(i, 10 + 0.1 * i, 10.1 + 0.1 * i, 9.95 + 0.1 * i, 10 + 0.1 * i) for i in range(40)]
    a = swing.analyze(up, turnover=8.0)
    ck = {k["key"]: k["ok"] for k in a["checks"]}
    assert ck == {"pattern": False, "trend": True, "active": True, "no_exit": True}        # 趋势、换手都对，但没出现买点形态
    assert a["checks_ok"] == 3 and not a["all_ok"]

    brk = up[:-1] + [bar(39, 13.9, 14.6, 13.85, 14.5, 3000)]                                 # 最后一天放量站上前 20 日最高
    b = swing.analyze(brk, turnover=8.0)
    assert "breakout" in keys(b) and b["all_ok"] and b["checks_ok"] == 4
    assert [k["detail"] for k in b["checks"] if k["key"] == "pattern"] == ["放量突破"]
    assert not swing.analyze(brk, turnover=30.0)["all_ok"]                                   # 换手率出了 5%~15%
    none = swing.analyze(brk)
    assert not none["all_ok"] and [k["detail"] for k in none["checks"] if k["key"] == "active"] == ["换手率取不到"]
    mid = swing.analyze(brk, frac=0.5, turnover=8.0)
    assert "盘中" in [k["detail"] for k in mid["checks"] if k["key"] == "active"][0]

    f = swing.analyze(flat(), turnover=8.0)
    assert not f["all_ok"] and not {k["key"]: k["ok"] for k in f["checks"]}["trend"]


def test_day_fraction_follows_the_trading_clock():
    at = lambda h, m: datetime(2026, 12, 11, h, m, tzinfo=CN)
    assert swing.day_fraction(at(10, 30), "2026-12-11") == 0.25 and swing.day_fraction(at(12, 0), "2026-12-11") == 0.5
    assert swing.day_fraction(at(14, 0), "2026-12-11") == 0.75 and swing.day_fraction(at(15, 10), "2026-12-11") == 1.0
    assert swing.day_fraction(at(9, 35), "2026-12-11") is None                                         # 开盘头 10 分钟不比量
    assert swing.day_fraction(at(10, 30), "2026-12-10") == 1.0                                         # 最后一根不是今天的：已经走完
    assert swing.trading_now(at(10, 0)) and not swing.trading_now(at(15, 10)) and not swing.trading_now(datetime(2026, 12, 12, 10, 0, tzinfo=CN))


def rank(rows, total=5583):
    return json.dumps({"code": 0, "data": {"total": total, "rank_list": [
        {"code": s, "name": n, "zxj": "10.5", "zdf": "1.2", "hsl": str(h), "turnover": str(amt), "state": st} for s, n, h, amt, st in rows]}})


def test_pool_keeps_only_active_non_st_stocks_and_stops_paging_when_amounts_get_small(monkeypatch):
    rows, total = swing.parse_rank(rank([("sz300364", "中文在线", 6.4, 98000, ""), ("bad", "x", 1, 1, "")]))
    assert total == 5583 and rows == [{"sym": "sz300364", "code": "300364", "name": "中文在线", "price": 10.5, "pct": 1.2, "turnover": 6.4,
                                       "amount_wan": 98000.0, "st": False, "halted": False}]
    with pytest.raises(QuoteError):
        swing.parse_rank("{}")
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        return rank([("sz300364", "中文在线", 6.4, 98000, ""), ("sh600001", "*ST 某某", 9, 50000, ""), ("sh600002", "停牌股", 9, 50000, "停牌"),
                     ("sh600003", "换手低", 1.5, 50000, ""), ("sh600004", "成交小", 9, 9000, "")])

    monkeypatch.setattr(swing, "_http_get", fake)
    monkeypatch.setattr(swing, "PAGE", 5)
    pool, total = swing.fetch_pool()
    assert [r["code"] for r in pool] == ["300364"] and len(calls) == 1 and "offset=0" in calls[0]      # 这一页末尾已经不到 1 亿：不再翻页


def kline_text(sym, bars):
    return json.dumps({"code": 0, "data": {sym: {"qfqday": [[b["t"], str(b["o"]), str(b["c"]), str(b["h"]), str(b["l"]), str(b["v"])] for b in bars]}}})


def qt(sym, b, ts="20261211150003", pc=10.0):
    f = [""] * 40
    f[3], f[4], f[5], f[6], f[30], f[33], f[34] = str(b["c"]), str(pc), str(b["o"]), str(b["v"]), ts, str(b["h"]), str(b["l"])
    return 'v_%s="%s";\n' % (sym, "~".join(f))


def test_todays_bar_comes_from_batch_quotes_and_unopened_stocks_are_dropped():
    b = bar(40, 10.1, 10.9, 10.0, 10.8, 2000)
    got = swing.parse_today(qt("sz300364", b) + qt("sh600000", dict(b, o=0)) + 'v_bad="1~2";\n' + "junk")
    assert got == {"sz300364": {"t": "2026-12-11", "o": 10.1, "h": 10.9, "l": 10.0, "c": 10.8, "v": 2000.0, "pc": 10.0}}


def _scan_fake(calls, hist_fail=(), day=None):
    """day = {"ts": 行情时间, "pc": {sym: 昨收}}：换一天的行情。"""
    today_hit, quiet = bar(40, 10.1, 10.9, 10.0, 10.8, 2000), bar(40, 10, 10.2, 9.8, 10)
    days, d = [], date(2026, 12, 10)
    while len(days) < 40:                                                                             # 到 12-10 为止的 40 个工作日
        if d.weekday() < 5:
            days.append(d.isoformat())
        d -= timedelta(days=1)
    old = [dict(b, t=t) for b, t in zip(flat(40), reversed(days))]

    def fake(url, headers, enc):
        calls.append(url)
        if "getBoardRankList" in url:
            return rank([("sz300364", "中文在线", 6.4, 98000, ""), ("sh600519", "安静的", 3, 50000, ""), ("sh600000", "取不到", 3, 40000, ""), ("sh600001", "没开盘", 3, 30000, "")])
        if "qt.gtimg.cn" in url:
            if day:
                return "".join(qt(sym, quiet, day["ts"], pc) for sym, pc in day["pc"].items())
            return qt("sz300364", today_hit) + qt("sh600519", quiet) + qt("sh600000", quiet) + qt("sh600001", dict(quiet, o=0))
        for sym in ("sz300364", "sh600519"):
            if sym in url and sym not in hist_fail:
                return kline_text(sym, old + [dict(quiet, t="2026-12-11")])        # 上游的历史里也带着今天这一根：要被行情拼的那根替换掉，不能重复
        raise ConnectionError()
    return fake


def test_scan_reports_only_buy_side_hits_and_skips_stocks_that_fail_to_load(monkeypatch):
    calls = []
    monkeypatch.setattr(swing, "_http_get", _scan_fake(calls))
    monkeypatch.setattr(swing.time, "sleep", lambda s: None)
    now = datetime(2026, 12, 11, 15, 30, tzinfo=CN)
    r = swing.run_scan(now)
    assert (r["market_total"], r["pool"], r["trading"], r["at"]) == (5583, 3, False, "2026-12-11 15:30")     # 没开盘的那只不进对照
    assert r["failed"] == 1                                                                           # 历史日 K 取不到的那只：跳过，并且记数
    assert [x["code"] for x in r["items"]] == ["300364"] and r["counts"] == {"breakout": 1, "retest": 0, "pullback": 0}
    assert r["all_ok"] == sum(1 for x in r["items"] if x["all_ok"]) and len(r["items"][0]["checks"]) == 4
    x = r["items"][0]
    assert x["name"] == "中文在线" and x["amount_yi"] == 9.8 and x["turnover"] == 6.4 and x["active"] and keys(x) == ["breakout"]
    assert x["date"] == "2026-12-11" and x["price"] == 10.8
    assert not any("web.ifzq.gtimg.cn" in u for u in calls)                                           # 不碰页面上日 K 用的那个地址

    def hist_calls(sym=""):
        return len([u for u in calls if "fqkline" in u and sym in u])

    assert hist_calls("sz300364") == 1 and hist_calls("sh600519") == 1
    assert swing._hist["sz300364"][1][-1] == {"t": "2026-12-11", "o": 10.1, "h": 10.9, "l": 10.0, "c": 10.8, "v": 2000.0}   # 收盘后：当天那根接到了存着的历史后面
    calls.clear()
    swing.run_scan(now)                                                                               # 再扫：取到过的历史不再取
    assert hist_calls("sz300364") == 0 and hist_calls("sh600519") == 0

    calls.clear()                                                                                     # 下个交易日（隔着周末）：昨收对得上存着的最后一根，还是不用取
    monkeypatch.setattr(swing, "_http_get", _scan_fake(calls, day={"ts": "20261214100000", "pc": {"sz300364": 10.8, "sh600519": 10.0}}))
    r = swing.run_scan(datetime(2026, 12, 14, 10, 0, tzinfo=CN))
    assert hist_calls() == 0 and r["pool"] == 2 and r["failed"] == 0 and r["trading"] and r["data_date"] == "2026-12-14"
    assert swing._hist["sz300364"][1][-1]["t"] == "2026-12-11"                                         # 盘中不往历史里接

    calls.clear()                                                                                     # 除权除息：昨收和存着的最后一根对不上，只重取这一只
    monkeypatch.setattr(swing, "_http_get", _scan_fake(calls, day={"ts": "20261214103000", "pc": {"sz300364": 9.6, "sh600519": 10.0}}))
    swing.run_scan(datetime(2026, 12, 14, 10, 30, tzinfo=CN))
    assert hist_calls("sz300364") == 1 and hist_calls("sh600519") == 0

    calls.clear()                                                                                     # 中间漏了交易日（12-15 没扫到）：重取
    monkeypatch.setattr(swing, "_http_get", _scan_fake(calls, day={"ts": "20261216100000", "pc": {"sh600519": 10.0}}))
    swing.run_scan(datetime(2026, 12, 16, 10, 0, tzinfo=CN))
    assert hist_calls("sh600519") == 1

    swing._hist["sz000001"] = ("2026-11-01", [])                                                      # 很久没再进名单的：清掉
    swing.run_scan(datetime(2026, 12, 16, 10, 5, tzinfo=CN))
    assert "sz000001" not in swing._hist and "sh600519" in swing._hist


def test_gap_check_only_treats_weekends_as_continuous():
    assert swing._gap_ok("2026-12-10", "2026-12-11") and swing._gap_ok("2026-12-11", "2026-12-14")
    assert not swing._gap_ok("2026-12-09", "2026-12-11") and not swing._gap_ok("2026-12-11", "2026-12-15") and not swing._gap_ok("坏的", "2026-12-11")


def test_scan_gives_up_instead_of_hammering_when_the_history_source_refuses(monkeypatch):
    calls = []
    monkeypatch.setattr(swing, "_http_get", _scan_fake(calls, hist_fail=("sz300364", "sh600519")))
    monkeypatch.setattr(swing.time, "sleep", lambda s: None)
    monkeypatch.setattr(swing, "GIVE_UP", 2)
    monkeypatch.setattr(swing, "WORKERS", 1)
    with pytest.raises(QuoteError):
        swing.run_scan(datetime(2026, 12, 11, 15, 30, tzinfo=CN))
    assert len([u for u in calls if "fqkline" in u]) == 4                                             # 两只各试两个地址就停，第三只不再去撞


def test_an_address_that_keeps_failing_is_dropped_for_the_rest_of_the_scan(monkeypatch):
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        if "proxy.finance.qq.com" in url and "fqkline" in url:
            return kline_text("sz300364", flat(40))
        raise ConnectionError()

    monkeypatch.setattr(swing, "_http_get", fake)
    monkeypatch.setattr(swing.time, "sleep", lambda s: None)
    monkeypatch.setattr(swing, "URL_GIVE_UP", 2)
    b = dict(bar(40, 10, 10.2, 9.8, 10), t="2026-12-11", pc=10.0)
    for i in range(5):
        swing._history({"sym": "sz30036%d" % i, "code": "300364"}, b)
    assert len([u for u in calls if "//ifzq.gtimg.cn" in u]) == 2 and len([u for u in calls if "proxy.finance" in u]) == 5


def test_history_requests_are_rate_limited(monkeypatch):
    slept = []
    monkeypatch.setattr(swing.time, "sleep", slept.append)
    for _ in range(3):
        swing._throttle()
    assert len(slept) == 2 and all(0 < x <= 2 / swing.HIST_RATE + 0.01 for x in slept)


def _wait():
    for _ in range(200):
        if not swing._state["running"]:
            return
        time.sleep(0.01)
    raise AssertionError("scan did not finish")


def test_scan_runs_in_the_background_is_cached_and_rescan_is_rate_limited(monkeypatch):
    runs = []

    def fake_run(now=None):
        runs.append(1)
        day = now.date().isoformat()
        return {"at": "x", "day": day, "data_date": day, "trading": swing.in_session(now), "market_total": 1, "pool": 1, "items": [], "counts": {}, "finished": time.time()}

    monkeypatch.setattr(swing, "run_scan", fake_run)
    closed = datetime(2026, 12, 11, 16, 0, tzinfo=CN)
    first = swing.get_scan(now=closed)
    assert first["running"] and first["result"] is None
    _wait()
    again = swing.get_scan(now=closed)
    assert not again["running"] and again["result"]["at"] == "x" and "finished" not in again["result"] and len(runs) == 1
    swing.get_scan(force=True, now=closed); _wait()
    assert len(runs) == 1                                                                              # 一分钟内不重扫
    swing._state["last_start"] -= swing.RESCAN_GAP + 1
    swing.get_scan(force=True, now=closed); _wait()
    assert len(runs) == 2
    swing.get_scan(now=datetime(2026, 12, 12, 23, 0, tzinfo=CN)); _wait()                               # 收盘后扫过：周末、第二天开盘前都不再扫
    swing.get_scan(now=datetime(2026, 12, 14, 9, 0, tzinfo=CN)); _wait()
    assert len(runs) == 2
    swing.get_scan(now=datetime(2026, 12, 14, 10, 0, tzinfo=CN)); _wait()                               # 开盘了：收盘后的结果不新鲜，重扫
    assert len(runs) == 3


def test_during_trading_the_scan_repeats_every_30_minutes_and_once_more_after_close(monkeypatch):
    runs = []

    def fake_run(now=None):
        runs.append(1)
        day = now.date().isoformat()
        return {"at": "x", "day": day, "data_date": holiday or day, "trading": swing.in_session(now) and not holiday, "market_total": 1, "pool": 1, "items": [], "counts": {}, "finished": time.time()}

    holiday = ""
    monkeypatch.setattr(swing, "run_scan", fake_run)
    mid = datetime(2026, 12, 14, 10, 0, tzinfo=CN)
    swing.get_scan(now=mid); _wait()
    swing.get_scan(now=mid); _wait()
    assert len(runs) == 1                                                                              # 30 分钟内：直接给上次的
    swing._state["result"]["finished"] -= 29 * 60
    swing.get_scan(now=mid); _wait()
    assert len(runs) == 1
    swing._state["result"]["finished"] -= 2 * 60
    swing.get_scan(now=mid); _wait()
    assert len(runs) == 2                                                                              # 满 30 分钟：重扫
    swing.get_scan(now=datetime(2026, 12, 14, 15, 10, tzinfo=CN)); _wait()
    assert len(runs) == 3                                                                              # 收盘后补一次，拿到收盘的数
    for t in (datetime(2026, 12, 14, 15, 30, tzinfo=CN), datetime(2026, 12, 14, 23, 0, tzinfo=CN), datetime(2026, 12, 15, 9, 39, tzinfo=CN)):
        swing._state["result"]["finished"] -= 3600
        swing.get_scan(now=t); _wait()
    assert len(runs) == 3                                                                              # 之后一直用收盘那次：当晚、第二天 9:40 以前都不扫
    swing.get_scan(now=datetime(2026, 12, 15, 9, 40, tzinfo=CN)); _wait()
    assert len(runs) == 4                                                                              # 第二天 9:40：开盘头 10 分钟过了，开始扫

    holiday = "2026-12-15"                                                                             # 节假日：扫一次发现行情不是今天的，当天就不再扫
    swing.get_scan(now=datetime(2026, 12, 16, 9, 45, tzinfo=CN)); _wait()
    assert len(runs) == 5 and not swing._state["result"]["trading"]
    for t in (datetime(2026, 12, 16, 10, 30, tzinfo=CN), datetime(2026, 12, 16, 14, 0, tzinfo=CN), datetime(2026, 12, 16, 16, 0, tzinfo=CN)):
        swing._state["result"]["finished"] -= 3600
        swing.get_scan(now=t); _wait()
    assert len(runs) == 5


def test_results_survive_a_restart_through_the_cache_file(monkeypatch, tmp_path):
    f = tmp_path / "c" / "swing.json"
    monkeypatch.setenv("T0_SWING_CACHE", str(f))
    runs = []

    def fake_run(now=None):
        runs.append(1)
        day = now.date().isoformat()
        swing._hist["sz300364"] = (day, [bar(1, 10, 10, 10, 10)])
        return {"at": "x", "day": day, "data_date": day, "trading": False, "market_total": 1, "pool": 1, "items": [{"code": "300364"}], "counts": {}, "finished": time.time()}

    monkeypatch.setattr(swing, "run_scan", fake_run)
    closed = datetime(2026, 12, 11, 16, 0, tzinfo=CN)
    swing.get_scan(now=closed); _wait()
    for _ in range(100):
        if f.exists():
            break
        time.sleep(0.02)
    assert f.exists() and not f.with_suffix(".tmp").exists()

    swing._state.update(result=None); swing._hist.clear()                                              # 模拟重启：内存里什么都没了
    monkeypatch.setattr(swing.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    swing.start_auto()                                                                                 # 启动时读回来
    monkeypatch.undo()
    monkeypatch.setattr(swing, "run_scan", fake_run)
    again = swing.get_scan(now=closed); _wait()
    assert again["result"]["items"] == [{"code": "300364"}] and not again["running"] and len(runs) == 1   # 不重扫
    assert swing._hist["sz300364"][0] == "2026-12-11" and swing._hist["sz300364"][1][0]["c"] == 10

    f.write_text("{坏的", "utf-8")                                                                     # 文件坏了：当作没有，不报错
    swing._state.update(result=None)
    monkeypatch.setenv("T0_SWING_CACHE", str(f))
    swing.load_cache()
    assert swing._state["result"] is None
    monkeypatch.setenv("T0_SWING_CACHE", "")
    assert swing.cache_path() is None


def test_auto_scan_backs_off_for_ten_minutes_after_a_failure_and_can_be_switched_off(monkeypatch):
    runs = []

    def boom(now=None):
        runs.append(1)
        raise QuoteError("上游不给")

    monkeypatch.setattr(swing, "run_scan", boom)
    mid = datetime(2026, 12, 14, 10, 0, tzinfo=CN)
    swing.get_scan(now=mid); _wait()
    swing._state["last_start"] -= 5 * 60
    swing.get_scan(now=mid); _wait()
    assert len(runs) == 1                                                                              # 失败后 10 分钟内自动的不再撞
    swing.get_scan(force=True, now=mid); _wait()
    assert len(runs) == 2                                                                              # 手动点的可以（过了一分钟）
    swing._state["last_start"] -= 11 * 60
    swing.get_scan(now=mid); _wait()
    assert len(runs) == 3

    started = []
    monkeypatch.setattr(swing.threading, "Thread", lambda **k: started.append(k) or type("T", (), {"start": lambda self: None})())
    swing.start_auto()
    assert not started                                                                                 # 测试环境里 T0_SWING_AUTO=0：不起后台线程
    monkeypatch.setenv("T0_SWING_AUTO", "1"); monkeypatch.setattr(swing, "_auto_started", [False])
    swing.start_auto(); swing.start_auto()
    assert len(started) == 1 and started[0]["target"] is swing.auto_loop                               # 只起一个


def test_a_failed_scan_reports_the_error_and_keeps_the_old_result(monkeypatch):
    def boom(now=None):
        raise QuoteError("排行数据的格式不对，暂时扫不了")

    monkeypatch.setattr(swing, "run_scan", boom)
    swing.get_scan(now=datetime(2026, 12, 11, 16, 0, tzinfo=CN)); _wait()
    s = swing.get_scan(now=datetime(2026, 12, 11, 16, 0, tzinfo=CN))
    assert s["error"] == "排行数据的格式不对，暂时扫不了" and s["result"] is None and not s["running"]    # 刚失败：不立刻再撞一次


@pytest.mark.usefixtures("stocks")
def test_endpoints_need_login_and_mine_uses_the_stock_list_with_holding_cost(client, monkeypatch):
    monkeypatch.setattr(swing, "run_scan", lambda now=None: {"at": "x", "trading": False, "market_total": 1, "pool": 1, "items": [], "counts": {}, "finished": time.monotonic()})
    assert anon(client, "GET", "/api/swing").status_code == 401 and anon(client, "GET", "/api/swing/mine").status_code == 401
    j = client.get("/api/swing").json()
    assert {r["key"] for r in j["rules"]} == set(swing.NAMES) and j["pool_rule"]["min_turnover"] == 2.0 and "running" in j
    got = []
    monkeypatch.setattr(swing, "mine", lambda items: got.append(items) or [{"code": i["code"]} for i in items])
    r = client.get("/api/swing/mine")
    assert r.status_code == 200 and CODE_A in [x["code"] for x in r.json()["items"]]
    assert all(set(i) == {"code", "name", "shares", "cost"} for i in got[0]) and all(i["cost"] is None for i in got[0])


def test_mine_checks_both_sides_and_reports_per_stock_errors(monkeypatch):
    from app import klines, quotes

    def kl(code, period):
        if code == "600000":
            raise QuoteError("没有找到这只股票的 K 线，请检查代码", not_found=True)
        return {"bars": flat()}

    monkeypatch.setattr(klines, "get_kline", kl)
    monkeypatch.setattr(quotes, "get_quote", lambda code: {"name": "行情里的名字", "turnover": 7.0, "quote_date": flat()[-1]["t"]})
    out = swing.mine([{"code": "300364", "name": "旧名", "cost": 10.6, "shares": 100}, {"code": "600000", "name": "坏的"}],
                     datetime(2026, 12, 11, 16, 0, tzinfo=CN))
    assert out[0]["name"] == "行情里的名字" and out[0]["turnover"] == 7.0 and "stop" in keys(out[0]) and out[0]["shares"] == 100
    assert out[1]["error"].startswith("没有找到") and swing.mine([]) == []


def test_page_and_nav_entry(client):
    html = client.get("/swing.html").text
    assert "短线筛选" in html and "不是投资建议" in html and "api/swing/mine" in html and "T+1" in html
    assert "swing.html" in client.get("/nav.js").text and "短线" in client.get("/nav.js").text
