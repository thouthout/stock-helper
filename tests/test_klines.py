"""K 线 / 分时：解析、备用源、缓存、熔断、接口的登录和参数校验。上游全部打桩，不访问网络。"""
import json

import pytest

from app import klines, quotes
from app.quotes import QuoteError
from test_auth import anon

CODE = "300364"


def tencent_kline(period="m5", rows=None, sym="sz300364"):
    rows = rows if rows is not None else [
        ["202611261120", "22.19", "22.20", "22.22", "22.15", "3836.00", {}, "5.80"],
        ["202611261125", "22.18", "22.16", "22.30", "22.16", "3186.00", {}, "4.82"],
    ]
    return json.dumps({"code": 0, "data": {sym: {"qt": {sym: ["51", "中文在线"]}, period: rows}}})


def tencent_minute(rows=None, sym="sz300364"):
    rows = rows if rows is not None else ["0930 22.43 3363 7543209.00", "0931 22.27 22310 50060336.19", "0932 22.24 31976 71578332.94"]
    qt = ["51", "中文在线", "300364", "22.16", "22.20", "22.43"]
    return json.dumps({"code": 0, "data": {sym: {"data": {"data": rows, "date": "20261126"}, "qt": {sym: qt}}}})


SINA = json.dumps([{"day": "2026-11-26 11:25:00", "open": "22.180", "high": "22.300", "low": "22.160", "close": "22.160", "volume": "319547"}])


@pytest.fixture(autouse=True)
def clean():
    from app import main

    for d in (klines._cache, klines._down_until, quotes._cache, quotes._down_until, main._quote_hits):
        d.clear()
    yield
    for d in (klines._cache, klines._down_until, main._quote_hits):
        d.clear()


# ---------------------------------------------------------------- 解析
def test_tencent_kline_maps_open_close_high_low_in_the_right_order():
    k = klines.parse_tencent_kline(tencent_kline(), CODE, "m5")
    assert k["source"] == "tencent" and k["period"] == "m5" and len(k["bars"]) == 2
    assert k["bars"][1] == {"t": "2026-11-26 11:25", "o": 22.18, "h": 22.30, "l": 22.16, "c": 22.16, "v": 3186.0}      # 腾讯给的是 开、收、高、低


def test_sina_kline_converts_volume_from_shares_to_lots():
    k = klines.parse_sina_kline(SINA, CODE, "m5")
    assert k["source"] == "sina" and k["bars"] == [{"t": "2026-11-26 11:25", "o": 22.18, "h": 22.3, "l": 22.16, "c": 22.16, "v": 3195.47}]


def test_minute_computes_per_minute_volume_and_average_price_line():
    m = klines.parse_tencent_minute(tencent_minute(), CODE)
    assert m["date"] == "2026-11-26" and m["prev_close"] == 22.20 and len(m["points"]) == 3
    p0, p1 = m["points"][0], m["points"][1]
    assert p0 == {"t": "09:30", "p": 22.43, "v": 3363.0, "avg": round(7543209.00 / 336300, 4)}
    assert p1["v"] == 22310 - 3363                                           # 累计量 → 这一分钟的量
    assert p1["avg"] == round(50060336.19 / 2231000, 4)                      # 均价线 = 累计成交额 / 累计成交股数


@pytest.mark.parametrize("text", ["", "not json", "{}", json.dumps({"data": {"sz300364": {"qt": {"sz300364": ["x"]}, "m5": [["bad"]]}}}),
                                  tencent_kline(rows=[["202611261120", "0", "22.2", "22.2", "22.1", "1"]]),          # 价格为 0
                                  tencent_kline(rows=[["202611261120", "22.2", "22.2", "22.0", "22.1", "1"]])])      # 最高 < 最低
def test_bad_tencent_kline_is_rejected_not_passed_on(text):
    with pytest.raises(QuoteError) as e:
        klines.parse_tencent_kline(text, CODE, "m5")
    assert not e.value.not_found


def test_unknown_stock_is_reported_as_not_found():
    empty = json.dumps({"code": 0, "data": {"sz300364": {"qt": {"sz300364": []}}}})
    with pytest.raises(QuoteError) as e:
        klines.parse_tencent_kline(empty, CODE, "m5")
    assert e.value.not_found
    with pytest.raises(QuoteError) as e:
        klines.parse_sina_kline("null", CODE, "m5")
    assert e.value.not_found


def test_minute_before_open_says_no_data_yet():
    with pytest.raises(QuoteError) as e:
        klines.parse_tencent_minute(tencent_minute(rows=[]), CODE)
    assert "还没有分时" in str(e.value) and not e.value.not_found


# ---------------------------------------------------------------- 备用源 / 缓存 / 熔断
def test_falls_back_to_sina_when_tencent_fails_and_then_skips_tencent_for_a_while(monkeypatch):
    calls = []

    def fake(url, headers, enc):
        calls.append("tencent" if "gtimg" in url else "sina")
        if "gtimg" in url:
            raise TimeoutError()
        assert headers.get("Referer")
        return SINA

    monkeypatch.setattr(klines, "_http_get", fake)
    assert klines.get_kline(CODE, "m5")["source"] == "sina"
    klines._cache.clear()
    assert klines.get_kline(CODE, "m5")["source"] == "sina"
    assert calls == ["tencent", "sina", "sina"]                              # 第二次没再去敲腾讯（熔断中）


def test_cache_is_per_stock_and_period(monkeypatch):
    urls = []

    def fake(url, headers, enc):
        urls.append(url)
        return tencent_kline("m15" if ",m15," in url else "m5")

    monkeypatch.setattr(klines, "_http_get", fake)
    klines.get_kline(CODE, "m5"); klines.get_kline(CODE, "m5"); klines.get_kline(CODE, "m15")
    assert len(urls) == 2 and ",m5,,320" in urls[0] and ",m15,,320" in urls[1] and "sz300364" in urls[0]


def test_not_found_does_not_try_the_fallback(monkeypatch):
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        return json.dumps({"code": 0, "data": {"sz300364": {"qt": {"sz300364": []}}}})

    monkeypatch.setattr(klines, "_http_get", fake)
    with pytest.raises(QuoteError):
        klines.get_kline(CODE, "m5")
    assert len(calls) == 1


# ---------------------------------------------------------------- 接口
def test_endpoints_require_login(client):
    assert anon(client, "GET", "/api/kline", params={"code": CODE}).status_code == 401
    assert anon(client, "GET", "/api/minute", params={"code": CODE}).status_code == 401


def test_kline_endpoint_returns_bars_and_validates_period(client, monkeypatch):
    monkeypatch.setattr(klines, "_http_get", lambda url, headers, enc: tencent_kline("m15" if ",m15," in url else "m5"))
    r = client.get("/api/kline", params={"code": CODE, "period": "m15"})
    assert r.status_code == 200 and r.json()["period"] == "m15" and len(r.json()["bars"]) == 2 and r.headers["cache-control"] == "no-store"
    assert client.get("/api/kline", params={"code": CODE}).json()["period"] == "m5"                    # 默认 5 分钟
    assert client.get("/api/kline", params={"code": CODE, "period": "m1"}).status_code == 422          # 不给 1 分钟
    assert client.get("/api/kline", params={"code": "BRK-B"}).status_code == 422


def test_minute_endpoint_and_error_codes(client, monkeypatch):
    monkeypatch.setattr(klines, "_http_get", lambda url, headers, enc: tencent_minute())
    r = client.get("/api/minute", params={"code": CODE})
    assert r.status_code == 200 and r.json()["points"][0]["t"] == "09:30"
    klines._cache.clear()

    def boom(url, headers, enc):
        raise TimeoutError()

    monkeypatch.setattr(klines, "_http_get", boom)
    assert client.get("/api/minute", params={"code": CODE}).status_code == 502


def test_market_data_shares_the_per_account_rate_limit(client, monkeypatch):
    from app import main

    monkeypatch.setattr(klines, "_http_get", lambda url, headers, enc: tencent_kline())
    monkeypatch.setattr(main, "QUOTE_LIMIT", 3)
    codes = [client.get("/api/kline", params={"code": CODE}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_chart_page_and_its_scripts_are_served_to_logged_in_users_only(client):
    r = client.get("/chart.html")
    assert r.status_code == 200 and "indicators.js" in r.text and "不是投资建议" in r.text and r.headers["cache-control"] == "no-store"
    assert client.get("/indicators.js").status_code == 200
    assert "K线指标" in client.get("/nav.js").text and "chart.html" in client.get("/nav.js").text
    assert anon(client, "GET", "/chart.html").status_code == 401
    assert anon(client, "GET", "/indicators.js").status_code == 401


def test_after_hours_fixed_price_points_are_left_out_of_the_minute_chart():
    rows = ["1459 23.20 900000 2024000000.00", "1500 23.21 910000 2047000000.00", "1505 23.21 910005 2047011605.00", "1507 23.21 910013 2047030173.00"]
    m = klines.parse_tencent_minute(tencent_minute(rows=rows), CODE)
    assert [p["t"] for p in m["points"]] == ["14:59", "15:00"]                # 15:00 收盘那一分钟保留，之后的盘后成交不要


def tencent_day(key="qfqday", rows=None, sym="sz300364"):
    rows = rows if rows is not None else [["2026-12-02", "23.480", "23.880", "24.340", "23.480", "662722.000"], ["2026-12-03", "23.47", "23.07", "23.98", "22.95", "589348", {"nd": "2026"}]]
    return json.dumps({"code": 0, "data": {sym: {key: rows, "qt": {sym: ["51", "中文在线"]}}}})


def test_daily_kline_reads_adjusted_bars_and_falls_back_to_plain_ones():
    k = klines.parse_tencent_day(tencent_day(), CODE)
    assert k["period"] == "day" and k["adjusted"] is True and k["bars"][-1] == {"t": "2026-12-03", "o": 23.47, "h": 23.98, "l": 22.95, "c": 23.07, "v": 589348.0}
    idx = klines.parse_tencent_day(tencent_day(key="day", sym="sh000001"), "sh000001")          # 指数没有复权数据
    assert idx["adjusted"] is False and len(idx["bars"]) == 2
    with pytest.raises(quotes.QuoteError) as e:
        klines.parse_tencent_day(json.dumps({"data": {"sz300364": {"qt": {}}}}), CODE)
    assert e.value.not_found
    for bad in ("", tencent_day(rows=[["20261203", "1", "1", "1", "1", "1"]]), tencent_day(rows=[["2026-12-03", "0", "1", "1", "1", "1"]])):
        with pytest.raises(quotes.QuoteError):
            klines.parse_tencent_day(bad, CODE)


def test_daily_endpoint_uses_only_the_daily_feed(client, monkeypatch):
    urls = []

    def fake(url, headers, enc):
        urls.append(url)
        return tencent_day()

    monkeypatch.setattr(klines, "_http_get", fake)
    r = client.get("/api/kline", params={"code": CODE, "period": "day"})
    assert r.status_code == 200 and r.json()["period"] == "day" and len(r.json()["bars"]) == 2
    assert len(urls) == 1 and "fqkline/get?param=sz300364,day,,," in urls[0] and urls[0].endswith(",qfq")
    assert client.get("/api/kline", params={"code": CODE, "period": "week"}).status_code == 422
    assert 'data-tab="day"' in client.get("/chart.html").text


def test_daily_bars_fall_back_to_the_other_tencent_addresses(monkeypatch):
    """web.ifzq 那个地址出过整条路径 501 的情况：换同一份数据的另外两个地址。"""
    import json as _json

    calls = []
    rows = [["2026-12-10", "22.88", "23.03", "23.35", "22.40", "453837.00", {}, "6.87", "104178.42", ""]]      # 第三个地址每行多几列

    def fake(url, headers, enc):
        calls.append(url)
        if "proxy.finance.qq.com" not in url:
            raise ConnectionError()
        return _json.dumps({"data": {"sz300364": {"qfqday": rows}}})

    monkeypatch.setattr(klines, "_http_get", fake)
    klines._cache.clear(); klines._down_until.clear()
    k = klines.get_kline("300364", "day")
    assert k["bars"] == [{"t": "2026-12-10", "o": 22.88, "h": 23.35, "l": 22.4, "c": 23.03, "v": 453837.0}]
    assert [u.split("/")[2] for u in calls] == ["web.ifzq.gtimg.cn", "ifzq.gtimg.cn", "proxy.finance.qq.com"]
    klines._cache.clear(); klines._down_until.clear()
