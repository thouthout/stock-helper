"""筹码分布（估算）：算法本身、现价以下占比、接口和 AI 工具。上游打桩，不访问网络。"""
import json

import pytest

from app import agent_tools, chips, quotes
from app.quotes import QuoteError
from test_auth import anon


def day(i, o, c, h, low, v):
    return {"date": "2026-01-%02d" % (i + 1), "o": o, "c": c, "h": h, "l": low, "v": v}


@pytest.fixture(autouse=True)
def clean():
    from app import main

    chips._cache.clear(); main._quote_hits.clear()
    yield
    chips._cache.clear()


def test_old_chips_fade_and_full_turnover_leaves_only_the_last_day():
    old = [day(i, 10, 10, 10.2, 9.8, 100) for i in range(25)]                 # 每天换手 1%（流通 100 万股，100 手）
    d = chips.compute(old + [day(25, 20, 20, 20.2, 19.8, 10000)], 1_000_000)  # 最后一天换手 100%：之前的筹码全换掉了
    assert abs(sum(d["pct"]) - 100) < 0.01 and d["days"] == 26
    assert sum(p for c, p in zip(d["prices"], d["pct"]) if c < 15) < 0.001 and 19.8 < d["avg_cost"] < 20.2
    assert chips.profit_ratio(d, 25) == 100 and chips.profit_ratio(d, 15) == 0 and 30 < chips.profit_ratio(d, 20) < 70
    half = chips.compute(old + [day(25, 20, 20, 20.2, 19.8, 5000)], 1_000_000)   # 换手 50%：新旧各一半（按换过手的归一）
    low_part = sum(p for c, p in zip(half["prices"], half["pct"]) if c < 15)
    assert 15 < low_part < 22 and half["covered_pct"] < 100                    # 旧的换过 22% 左右、再剩一半是 11%，新的 50%：11 ÷ 61 ≈ 18%
    assert half["band90"]["low"] < 10.3 and half["band90"]["high"] > 19.7 and half["band70"]["concentration"] <= half["band90"]["concentration"]


def test_triangle_puts_more_near_the_average_price():
    d = chips.compute([day(i, 10, 10, 12, 8, 1000) for i in range(30)], 1_000_000, buckets=40)
    mid, edge = d["pct"][20], d["pct"][0]
    assert mid > edge * 5 and abs(d["avg_cost"] - 10) < 0.05


def test_too_short_or_no_float_is_refused():
    for days, shares in (([day(i, 10, 10, 11, 9, 100) for i in range(5)], 1e6), ([day(i, 10, 10, 11, 9, 100) for i in range(30)], 0), ([day(i, 10, 10, 10, 10, 100) for i in range(30)], 1e6)):
        with pytest.raises(QuoteError) as e:
            chips.compute(days, shares)
        assert e.value.not_found


def kline_text(sym="sz300364", key="qfqday", n=30):
    rows = [["2026-01-%02d" % (i + 1), "10.0", "10.0", "10.5", "9.5", "1000.0"] for i in range(n)] + [["2026-02-01", "0", "0", "0", "0", "0"], ["bad"]]
    return json.dumps({"code": 0, "data": {sym: {key: rows}}})


def test_parse_skips_suspended_days_and_reads_unadjusted_when_that_is_all_there_is():
    assert len(chips.parse_days(kline_text(), "sz300364")) == 30 and len(chips.parse_days(kline_text(key="day"), "sz300364")) == 30
    for bad in ("", "{}", json.dumps({"data": {"sz300364": []}})):
        with pytest.raises(QuoteError):
            chips.parse_days(bad, "sz300364")


def stub(monkeypatch, quote=None, text=None):
    urls = []
    monkeypatch.setattr(quotes, "get_quote", lambda code, now=None: quote or {"code": code, "name": "中文在线", "price": 10.2, "free_mcap_yi": 1.02})   # 流通 1000 万股
    def fake(url, headers, enc):
        urls.append(url)
        if isinstance(text, Exception):
            raise text
        return text or kline_text()
    monkeypatch.setattr(chips, "_http_get", fake)
    return urls


def test_endpoint_tool_and_page(client, monkeypatch):
    urls = stub(monkeypatch)
    assert anon(client, "GET", "/api/chips", params={"code": "300364"}).status_code == 401
    r = client.get("/api/chips", params={"code": "300364"})
    j = r.json()
    assert r.status_code == 200 and len(j["prices"]) == len(j["pct"]) == chips.BUCKETS and j["days"] == 30 and 50 < j["profit_pct"] < 100 and j["price"] == 10.2
    client.get("/api/chips", params={"code": "300364"})
    assert len(urls) == 1 and "param=sz300364,day,,,250,qfq" in urls[0]
    t = agent_tools.build("alice")["get_chip_distribution"].fn({"code": "300364"})
    assert t["pct_of_chips_with_cost_below_price"] == j["profit_pct"] and len(t["densest_price_levels"]) == 5 and "估算" in t["note"] and "不是买卖信号" in t["note"]
    page = client.get("/").text
    assert "chips?code=" in page and "这是估算，不是交易所数据" in page
    assert client.get("/api/chips", params={"code": "AAPL"}).status_code == 422


def test_etf_without_float_cap_is_404_and_upstream_failure_is_502(client, monkeypatch):
    stub(monkeypatch, quote={"code": "510300", "name": "沪深300ETF", "price": 4.0, "free_mcap_yi": 0})
    assert client.get("/api/chips", params={"code": "510300"}).status_code == 404
    stub(monkeypatch, text=ConnectionError())
    assert client.get("/api/chips", params={"code": "300364"}).status_code == 502
