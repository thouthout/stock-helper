"""个股资金流向（腾讯财经口径）：解析、克制地访问（缓存、失败后歇一会儿、旧结果先顶上）、接口、AI 助手工具。上游全部打桩，不访问网络。"""
import json

import pytest

from app import agent_tools, fundflow
from app.quotes import QuoteError
from test_auth import anon

REAL_DAY_CHANGES = fundflow._day_changes          # 下面的 fixture 默认把它换掉，测它本身时再换回来

ROWS = ["2026-12-02 09:31,-7068466.0,5095303.0,1973163.0,-3010732.0,-4057734.0",
        "2026-12-02 13:01,-89519982.0,57355869.0,32164120.0,-29923456.0,-59596526.0",
        "2026-12-02 15:00,-109013698.0,86497183.0,22516515.0,-44214467.0,-64799231.0"]


def body(rows=ROWS, code="300364", sym=None, today=None):
    """测试里的行沿用「日期 时间,主力,小单,中单,大单,超大单」的写法，这里转成腾讯接口的样子"""
    sym = sym or ("sh" if code[0] == "6" else "sz") + code
    mins = []
    for r in rows:
        f = r.split(",")
        if len(f) < 6:
            mins.append({"time": r})
            continue
        mins.append({"time": f[0].replace("-", "").replace(" ", "").replace(":", ""), "Price": "23.98", "MainNetInflow": f[1].replace(".0", ""), "SmallNetInflow": f[2].replace(".0", ""),
                     "NormalNetInflow": f[3].replace(".0", ""), "BigNetInflow": f[4].replace(".0", ""), "SuperNetInflow": f[5].replace(".0", "")})
    return json.dumps({"code": 0, "data": {"todayFundTrend": {"stockCode": sym, "minList": mins}, "todayFundFlow": today or {"stockCode": sym, "mainIn": "561642899", "mainOut": "670656597"},
                                           "historyFundFlow": {"oneDayKlineList": [{"date": "2026-12-01", "mainNetIn": "-324650177", "price": "23.85", "avgIn": "1"}, {"date": "2026-11-30", "mainNetIn": "-8111208", "price": "24.9"},
                                                                                   {"date": "2026-12-02", "mainNetIn": "1", "price": "1"}, {"date": "bad"}, {"mainNetIn": "x"}]}}})


@pytest.fixture(autouse=True)
def flow_env(monkeypatch):
    from app import main

    def no_turnover(code):
        raise ConnectionError()

    monkeypatch.setattr(fundflow, "_day_changes", no_turnover)
    monkeypatch.setattr(fundflow, "_turnover_inputs", no_turnover)       # 默认取不到换手率：不能影响资金流向本身，也不让测试去连网
    fundflow._cache.clear(); fundflow._rest_until.clear(); main._quote_hits.clear()
    yield
    fundflow._cache.clear(); fundflow._rest_until.clear()


def test_last_minute_is_the_running_total_and_main_force_is_super_plus_large():
    f = fundflow.parse(body(), "300364")
    assert (f["date"], f["time"], f["closed"], f["main_net"]) == ("2026-12-02", "15:00", True, -109013698)       # 净流出 1.09 亿
    assert {t["name"]: t["net"] for t in f["tiers"]} == {"超大单": -64799231, "大单": -44214467, "中单": 22516515, "小单": 86497183}
    assert f["tiers"][0]["net"] + f["tiers"][1]["net"] == f["main_net"] and f["main_is"] == "超大单 + 大单"
    assert [p["t"] for p in f["points"]] == ["09:31", "13:01", "15:00"] and f["points"][0] == {"t": "09:31", "main": -7068466, "super": -4057734, "large": -3010732, "medium": 1973163, "small": 5095303}
    assert f["source_name"] == "腾讯财经" and f["stale"] is False and (f["main_in"], f["main_out"]) == (561642899, 670656597)
    assert f["days"] == [{"date": "2026-11-30", "main": -8111208, "price": 24.9}, {"date": "2026-12-01", "main": -324650177, "price": 23.85},
                         {"date": "2026-12-02", "main": -109013698, "price": None}]         # 按日期排好；今天用走势的最后一个点，不用历史段里的
    early = fundflow.parse(body(ROWS[:2]), "300364")
    assert early["closed"] is False and early["main_in"] is None                # 流入流出和走势的最后一点对不上（不是同一时刻的），就不给


def test_only_the_latest_day_is_kept_and_a_changed_column_order_is_refused():
    f = fundflow.parse(body(["2026-12-01 15:00,-330150000.0,295810000.0,34340000.0,-123700000.0,-206450000.0"] + ROWS[:1]), "300364")
    assert f["date"] == "2026-12-02" and len(f["points"]) == 1
    with pytest.raises(QuoteError):                                               # 主力 ≠ 超大单 + 大单：说明列对不上了，宁可不要
        fundflow.parse(body(["2026-12-02 09:31,-7068466.0,5095303.0,1973163.0,-3010732.0,-999.0"]), "300364")


@pytest.mark.parametrize("text", ["", "not json", "{}", json.dumps({"data": None}), body(code="000001"), body(rows=[]), body(rows=["bad"]), body(rows=["2026-12-02 09:31,a,b,c,d,e"]), json.dumps({"data": {"todayFundTrend": None}})])
def test_missing_or_wrong_data_is_rejected(text):
    with pytest.raises(QuoteError):
        fundflow.parse(text, "300364")


def test_requests_are_cached_and_the_market_number_is_right(monkeypatch):
    urls = []

    def fake(url, headers, enc):
        urls.append(url.split("code=")[1].split("&")[0])
        assert url.startswith("https://proxy.finance.qq.com/") and "todayFundTrend" in url
        return body(code="600519") if "sh600519" in url else body()

    monkeypatch.setattr(fundflow, "_http_get", fake)
    fundflow.get_flow("300364"); fundflow.get_flow("300364"); fundflow.get_flow("600519")
    assert urls == ["sz300364", "sh600519"]                                      # 同一只第二次走缓存
    with pytest.raises(QuoteError):
        fundflow.get_flow("AAPL")


def test_after_a_refusal_it_rests_and_serves_the_recent_result_marked_stale(monkeypatch):
    calls = []
    clock = [1000.0]
    monkeypatch.setattr(fundflow.time, "monotonic", lambda: clock[0])

    def ok(url, headers, enc):
        calls.append("ok")
        return body(ROWS[:2])

    def refused(url, headers, enc):
        calls.append("refused")
        raise ConnectionError("Remote end closed connection without response")

    monkeypatch.setattr(fundflow, "_http_get", ok)
    assert fundflow.get_flow("300364")["stale"] is False
    monkeypatch.setattr(fundflow, "_http_get", refused)
    clock[0] += fundflow.CACHE_TTL + 1                                            # 缓存过期，去取新的，被拒绝
    f = fundflow.get_flow("300364")
    assert f["stale"] is True and f["main_net"] == -89519982 and calls == ["ok", "refused"]
    clock[0] += 10
    assert fundflow.get_flow("300364")["stale"] is True and calls == ["ok", "refused"]                     # 歇着：不再去敲
    with pytest.raises(QuoteError) as e:
        fundflow.get_flow("600519")                                                # 别的股票没有旧结果，也不去敲
    assert "暂时取不到" in str(e.value) and calls == ["ok", "refused"]
    clock[0] += fundflow.STALE_OK                                                  # 旧结果也太旧了，歇够了：再试一次，还是被拒 → 报错
    with pytest.raises(QuoteError):
        fundflow.get_flow("300364")
    assert calls == ["ok", "refused", "refused"]
    monkeypatch.setattr(fundflow, "_http_get", ok)
    clock[0] += fundflow.REST_SECONDS + 1
    assert fundflow.get_flow("300364")["stale"] is False                           # 它恢复了，就恢复正常


def test_unknown_stock_is_an_error_and_does_not_trigger_the_rest(monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: json.dumps({"data": None}))
    with pytest.raises(QuoteError) as e:
        fundflow.get_flow("300364")
    assert e.value.not_found and not fundflow._rest_until


def test_endpoint_needs_login_and_reports_errors(client, monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: body())
    assert anon(client, "GET", "/api/fundflow", params={"code": "300364"}).status_code == 401
    r = client.get("/api/fundflow", params={"code": "300364"})
    assert r.status_code == 200 and r.json()["main_net"] == -109013698 and len(r.json()["points"]) == 3 and r.headers["cache-control"] == "no-store"
    assert client.get("/api/fundflow", params={"code": "BRK-B"}).status_code == 422
    assert client.get("/api/fundflow/trend", params={"code": "300364"}).status_code == 404         # 走势和汇总是同一份，不再有单独的接口
    fundflow._cache.clear()

    def refused(url, headers, enc):
        raise ConnectionError()

    monkeypatch.setattr(fundflow, "_http_get", refused)
    assert client.get("/api/fundflow", params={"code": "300364"}).status_code == 502
    page = client.get("/").text
    assert "fundflow?code=" in page and "setFlowMode" in page and "主力资金（腾讯）" in page and "东财）" not in page and "fundflow/trend" not in page      # 页面只按东财口径显示，不再单独取走势


def test_assistant_tool_says_outflow_names_the_source_and_samples_the_day(monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: body())
    t = agent_tools.build("alice")["get_fund_flow"].fn({"code": "300364"})
    assert (t["source"], t["main_net_wan"], t["main_direction"], t["data_date"], t["data_time"]) == ("腾讯财经", -10901.4, "净流出", "2026-12-02", "15:00")
    assert t["net_by_order_size_wan"] == {"超大单": -6479.9, "大单": -4421.4, "中单": 2251.7, "小单": 8649.7}
    assert [p["time"] for p in t["main_net_during_the_day_wan"]] == ["09:31", "13:01", "15:00"]
    assert "不等于机构" in t["note"] and "腾讯财经的口径" in t["note"] and "data_date" in t["note"]
    assert (t["main_in_wan"], t["main_out_wan"]) == (56164.3, 67065.7) and t["main_net_by_day_wan"][-2:] == [{"date": "2026-12-01", "main_net": -32465.0}, {"date": "2026-12-02", "main_net": -10901.4}]


def test_daily_turnover_is_added_from_volume_and_todays_comes_from_the_quote(monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: body())
    monkeypatch.setattr(fundflow, "_turnover_inputs", lambda code: (10_000_000.0, {"2026-11-30": 5000.0, "2026-12-01": 12000.0, "2026-12-02": 1.0}, 10.02, "2026-12-02"))
    d = {x["date"]: x.get("turnover") for x in fundflow.get_flow("300364")["days"]}
    assert d == {"2026-11-30": 5.0, "2026-12-01": 12.0, "2026-12-02": 10.02}        # 成交量(手)×100 ÷ 流通股本；今天用行情里现成的
    fundflow._cache.clear()
    monkeypatch.setattr(fundflow, "_turnover_inputs", lambda code: (0.0, {}, None, None))
    assert all("turnover" not in x for x in fundflow.get_flow("300364")["days"])


def test_daily_change_is_added_from_adjusted_closes_and_todays_from_the_quote(monkeypatch):
    from app import klines, quotes

    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: body())
    bars = [{"t": "2026-11-27", "c": 20.0}, {"t": "2026-11-30", "c": 22.0}, {"t": "2026-12-01", "c": 19.8}, {"t": "2026-12-02", "c": 19.8}]
    monkeypatch.setattr(klines, "get_kline", lambda code, period: {"bars": bars})
    monkeypatch.setattr(quotes, "get_quote", lambda code: {"quote_date": "2026-12-02", "price": 20.79, "prev_close": 19.8})
    monkeypatch.setattr(fundflow, "_day_changes", REAL_DAY_CHANGES)
    d = {x["date"]: x.get("chg") for x in fundflow.get_flow("300364")["days"]}
    assert d == {"2026-11-30": 10.0, "2026-12-01": -10.0, "2026-12-02": 5.0}        # 今天用现价比昨收，不用日 K 最后一根
    fundflow._cache.clear()
    monkeypatch.setattr(quotes, "get_quote", lambda code: (_ for _ in ()).throw(ConnectionError()))
    assert fundflow.get_flow("300364")["days"][-1]["chg"] == 0.0                   # 行情取不到：退回日 K 自己的收盘价
    fundflow._cache.clear()
    monkeypatch.setattr(klines, "get_kline", lambda code, period: (_ for _ in ()).throw(ConnectionError()))
    assert all("chg" not in x for x in fundflow.get_flow("300364")["days"])


TODAY_SH = {"stockCode": "sh000001", "mainIn": "561642899", "mainOut": "670656597", "retailIn": "900", "retailOut": "800"}


def _market_fake(calls=None, sz_rows=ROWS):
    def fake(url, headers, enc):
        if calls is not None:
            calls.append(url)
        if "code=sh000001" in url:
            return body(code="000001", sym="sh000001", today=TODAY_SH)
        return body(rows=sz_rows, code="399001", sym="sz399001", today=dict(TODAY_SH, stockCode="sz399001"))
    return fake


def test_market_flow_adds_shanghai_and_shenzhen_and_retail_is_medium_plus_small(monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", _market_fake())
    m = fundflow.get_market_flow()
    assert (m["code"], m["date"], m["time"], m["closed"]) == ("market", "2026-12-02", "15:00", True)
    assert m["main_net"] == -109013698 * 2 and m["retail_net"] == (22516515 + 86497183) * 2 == -m["main_net"]
    assert {t["name"]: t["net"] for t in m["tiers"]}["超大单"] == -64799231 * 2
    assert (m["main_in"], m["main_out"], m["retail_in"], m["retail_out"]) == (561642899 * 2, 670656597 * 2, 1800, 1600)
    assert [d["date"] for d in m["days"]] == ["2026-11-30", "2026-12-01", "2026-12-02"] and m["days"][0]["main"] == -8111208 * 2 and m["days"][-1]["main"] == m["main_net"]
    assert len(m["points"]) == len(fundflow.parse(body(), "300364")["points"])


def test_market_flow_only_adds_minutes_both_markets_have_and_tolerates_the_small_upstream_gap(monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", _market_fake(sz_rows=ROWS[:-1]))            # 深市少最后一分钟：合计停在两边都有的那一分钟，分开的流入流出不给
    m = fundflow.get_market_flow()
    assert m["time"] == m["points"][-1]["t"] < "15:00" and not m["closed"] and m["main_in"] is None
    f = ROWS[-1].split(",")
    off = ",".join([f[0], str(float(f[1]) + 270_000_000)] + f[2:])                           # 指数的分钟数据里主力比「超大单 + 大单」多出两亿多：大盘放行，个股照旧拒绝
    assert fundflow.parse(body(rows=[off], code="000001", sym="sh000001"), "000001", fundflow.MARKET_SLACK)["main_net"] == round(float(f[1]) + 270_000_000)
    with pytest.raises(QuoteError):
        fundflow.parse(body(rows=[off]), "300364")


def test_market_flow_endpoint_needs_login_caches_and_reports_errors(client, monkeypatch):
    calls = []
    monkeypatch.setattr(fundflow, "_http_get", _market_fake(calls))
    assert anon(client, "GET", "/api/marketflow").status_code == 401
    r = client.get("/api/marketflow")
    assert r.status_code == 200 and r.json()["name"] == "沪深两市" and len(calls) == 2
    assert client.get("/api/marketflow").json() == r.json() and len(calls) == 2
    fundflow._cache.clear()

    def boom(url, headers, enc):
        raise ConnectionError()

    monkeypatch.setattr(fundflow, "_http_get", boom)
    assert client.get("/api/marketflow").status_code == 502


def test_page_has_the_market_flow_row_and_says_what_it_is_not():
    from pathlib import Path

    html = Path("static/index.html").read_text(encoding="utf-8")
    assert "marketflow" in html and "mktFlowChart" in html and "没有「游资」这一项" in html and "不是买卖信号" in html
