"""大盘指数也能看分时和 K 线：指数带交易所前缀（和股票代码会撞），只认名单里的九个。上游打桩，不访问网络。"""
import json

import pytest

from app import klines, market, quotes


@pytest.fixture(autouse=True)
def clean():
    from app import main

    klines._cache.clear(); klines._down_until.clear(); main._quote_hits.clear()
    yield
    klines._cache.clear(); klines._down_until.clear()


def test_only_listed_indexes_get_a_symbol_and_stocks_are_unchanged():
    assert quotes.symbol("sh000001") == "sh000001" and quotes.symbol("000001") == "sz000001" and quotes.symbol("600519") == "sh600519"
    assert quotes.symbol("sh600519") is None and quotes.symbol("sh000002") is None and quotes.symbol("AAPL") is None
    assert set(quotes.INDEX_NAMES) == set(market.IDX)                       # 顶上那条里的指数，个个都能点进来


def minute_text(sym, rows):
    return json.dumps({"code": 0, "data": {sym: {"data": {"date": "20261203", "data": rows}, "qt": {sym: ["1", "x", sym[2:], "3665.78", "3667.76"]}}}})


def test_index_minute_uses_the_average_level_and_accepts_rows_without_amount():
    m = klines.parse_tencent_minute(minute_text("sh000001", ["0930 3600.00 100 1000000.0", "0931 3610.00 300 3200000.0", "0932 3620.00 350 3900000.0"]), "sh000001")
    assert m["is_index"] and [p["avg"] for p in m["points"]] == [3600.0, 3605.0, 3610.0] and [p["v"] for p in m["points"]] == [100, 200, 50]
    assert m["prev_close"] == 3667.76 and m["code"] == "sh000001"
    b = klines.parse_tencent_minute(minute_text("bj899050", ["0930 873.63 70500", "0931 872.60 319139"]), "bj899050")          # 北证50 没有成交额那一列
    assert [p["p"] for p in b["points"]] == [873.63, 872.6] and b["points"][1]["avg"] == 873.115
    with pytest.raises(quotes.QuoteError):                                   # 股票少一列还是算格式不对
        klines.parse_tencent_minute(minute_text("sz300364", ["0930 23.98 100"]), "300364")
    s = klines.parse_tencent_minute(minute_text("sz300364", ["0930 24.00 100 240000.0"]), "300364")
    assert s["is_index"] is False and s["points"][0]["avg"] == 24.0


def test_endpoints_accept_an_index_and_refuse_other_prefixed_codes(client, monkeypatch):
    seen = []

    def fake(url, headers, enc):
        seen.append(url)
        return minute_text("sh000001", ["0930 3600.00 100 1000000.0"])

    monkeypatch.setattr(klines, "_http_get", fake)
    r = client.get("/api/minute", params={"code": "sh000001"})
    assert r.status_code == 200 and r.json()["is_index"] and seen[0].endswith("code=sh000001")
    for bad in ("sh600519", "sz000001", "sh000002", "hk00700"):
        assert client.get("/api/minute", params={"code": bad}).status_code == 422
        assert client.get("/api/kline", params={"code": bad}).status_code == 422
        assert client.get("/api/quote", params={"code": bad}).status_code == 422
    assert len(seen) == 1


def test_pages_link_the_index_strip_to_the_chart(client):
    assert 'chart.html?code=' in client.get("/").text
    page = client.get("/chart.html").text
    assert all(sym in page for sym in market.IDX) and "rulesCard" in page
