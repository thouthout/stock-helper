"""历史相似情形统计：条件的判断和回测用的是同一套定义，统计表原样给出，不把它说成预测。上游打桩，不访问网络。"""
import pytest

from app import agent_tools, klines, quotes, similar
from app.quotes import QuoteError
from test_auth import anon


def bars(closes, vols=None, lows=None):
    vols = vols or [1000] * len(closes)
    return [{"t": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28), "o": c, "h": c * 1.01, "l": (lows[i] if lows else c * 0.99), "c": c, "v": vols[i]} for i, c in enumerate(closes)]


FLAT = [10 + 0.02 * (i % 5) for i in range(80)]


@pytest.fixture(autouse=True)
def clean():
    from app import main

    main._quote_hits.clear()


def test_every_backtested_condition_has_a_rule_and_stats_are_complete():
    names = {c["name"] for c in similar.STATS["conditions"]}
    assert set(similar.flags(bars(FLAT))) == names and len(names) == 26
    for c in similar.STATS["conditions"]:
        assert set(c["horizons"]) == {"1", "3", "5", "10"} and c["verdict"] in ("none", "faded", "down", "up") and c["verdict_text"]
    assert set(similar.STATS["baseline"]) == {"1", "3", "5", "10"}
    assert sum(1 for c in similar.STATS["conditions"] if c["verdict"] == "none") >= 15            # 回测的结论：多数条件没有区别；如果哪天这条不成立了，页面上的话也得改


def test_break_below_lower_band_with_heavy_volume_and_oversold_kdj():
    f = similar.flags(bars(FLAT + [9.4, 8.9, 8.3], vols=[1000] * 82 + [3000]))                 # 连跌三天：J 才会掉到 0 以下
    on = {k for k, v in f.items() if v}
    assert {"布林｜收盘跌破下轨", "KDJ｜J < 0", "量比｜> 2 且下跌", "组合｜跌破下轨 + J < 0", "组合｜跌破下轨 + 量比 > 2"} <= on
    assert not f["量比｜> 3"] and not f["布林｜收盘突破上轨"] and not f["MACD｜金叉"]


def test_break_above_upper_band_and_quiet_up_day():
    f = similar.flags(bars(FLAT + [10.6, 11.1, 11.7], vols=[1000] * 82 + [3500]))
    assert f["布林｜收盘突破上轨"] and f["量比｜> 2 且上涨"] and f["量比｜> 3"] and f["组合｜突破上轨 + 量比 > 2"] and f["KDJ｜J > 100"] and f["组合｜突破上轨 + J > 100"]
    g = similar.flags(bars(FLAT + [10.09], vols=[1000] * 80 + [400]))
    assert g["量比｜< 0.5 且上涨"] and not g["量比｜< 0.5 且下跌"]


def test_macd_cross_is_split_by_the_zero_line():
    down_then_up = [20 - 0.1 * i for i in range(70)]
    seen = set()
    for step in range(1, 12):
        f = similar.flags(bars(down_then_up + [13.1 + 0.25 * k for k in range(step)]))
        seen |= {k for k, v in f.items() if v and k.startswith("MACD")}
    assert {"MACD｜金叉", "MACD｜零轴下金叉"} <= seen and "MACD｜零轴上金叉" not in seen and "MACD｜死叉" not in seen


def stub(monkeypatch, closes, closed=True, vols=None):
    b = bars(closes, vols)
    monkeypatch.setattr(klines, "get_kline", lambda code, period: {"code": code, "period": period, "bars": list(b)})
    monkeypatch.setattr(quotes, "get_quote", lambda code, now=None: {"code": code, "closed": closed, "quote_date": b[-1]["t"]})
    return b


def test_intraday_uses_the_last_finished_day(monkeypatch):
    b = stub(monkeypatch, FLAT + [8.5], closed=False)
    r = similar.get("300364")
    assert r["as_of"] == b[-2]["t"] and not any(c["active"] for c in r["conditions"] if c["name"] == "布林｜收盘跌破下轨")     # 今天那根破位的还没收盘：不算
    stub(monkeypatch, FLAT + [8.5], closed=True)
    r = similar.get("300364")
    assert r["as_of"] == b[-1]["t"] and r["active_count"] >= 1 and len(r["conditions"]) == 26
    on = [c for c in r["conditions"] if c["active"]]
    assert on[0]["horizons"]["5"]["n"] > 1000 and r["baseline"]["5"]["up_pct"] < 50


def test_recent_days_list_past_triggers_but_not_today(monkeypatch):
    b = stub(monkeypatch, FLAT + [8.5, 8.6, 8.7])
    r = similar.get("300364")
    assert r["recent"] and all(x["date"] != r["as_of"] for x in r["recent"]) and any(x["date"] == b[-3]["t"] and "布林｜收盘跌破下轨" in x["names"] for x in r["recent"])


def test_etf_new_listing_and_bad_code_are_refused(monkeypatch):
    stub(monkeypatch, FLAT[:30])
    for code in ("510300", "159915", "300364"):
        with pytest.raises(QuoteError) as e:
            similar.get(code)
        assert e.value.not_found
    with pytest.raises(QuoteError):
        similar.get("sh000001")


def test_endpoint_page_and_assistant_tool(client, monkeypatch):
    stub(monkeypatch, FLAT + [8.5])
    assert anon(client, "GET", "/api/similar", params={"code": "300364"}).status_code == 401
    r = client.get("/api/similar", params={"code": "300364"})
    assert r.status_code == 200 and r.json()["active_count"] >= 1
    assert client.get("/api/similar", params={"code": "510300"}).status_code == 404
    page = client.get("/").text
    assert "similar?code=" in page and "这是历史统计，不是预测" in page
    t = agent_tools.build("alice")["get_similar_history"].fn({"code": "300364"})
    met = {x["condition"]: x for x in t["conditions_met"]}
    assert "布林｜收盘跌破下轨" in met and met["布林｜收盘跌破下轨"]["conclusion"] and "不是预测" in t["note"] and "不能把它说成上涨或下跌的概率" in t["note"]
    assert t["baseline_any_day"]["pct_up_after_5d"] < 50
