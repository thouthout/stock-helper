"""个股资金流向：两个数据源的解析、主用和备用怎么切、缓存、接口、AI 助手工具。上游全部打桩，不访问网络。"""
import json
from datetime import datetime

import pytest

from app import agent_tools, fundflow, quotes
from app.quotes import CN, QuoteError
from test_auth import anon

SINA = json.dumps({"r0_in": "377398817.22", "r0_out": "158444587.80", "r0": "564846423.66", "r1_in": "280769279.63", "r1_out": "300458979.46", "r1": "616999062.99",
                   "r2_in": "85606763.80", "r2_out": "102055659.68", "r2": "201007816.78", "r3_in": "11312482.90", "r3_out": "15462538.26", "r3": "29357840.16",
                   "name": "易点天下", "trade": "30.4900", "changeratio": "0.0339098", "netamount": "178665578.35"})
TS = int(datetime(2026, 12, 2, 15, 11, tzinfo=CN).timestamp())


def em(code="301171", **over):
    d = {"f57": code, "f58": "易点天下", "f86": TS, "f135": 539527606.0, "f136": 521574223.0, "f137": 17953383.0, "f138": 135280950.0, "f139": 125265055.0, "f140": 10015895.0,
         "f141": 404246656.0, "f142": 396309168.0, "f143": 7937488.0, "f144": 457769984.0, "f145": 483350240.0, "f146": -25580256.0, "f147": 433272784.0, "f148": 425645904.0, "f149": 7626880.0}
    d.update(over)
    return json.dumps({"rc": 0, "data": d})


@pytest.fixture(autouse=True)
def flow_env():
    from app import main

    fundflow._cache.clear(); fundflow._down_until.clear(); main._quote_hits.clear()
    yield
    fundflow._cache.clear(); fundflow._down_until.clear()


def test_sina_main_force_is_the_two_largest_order_sizes_added_up():
    f = fundflow.parse_sina(SINA, "301171")
    assert round(f["main_in"], 2) == 658168096.85 and round(f["main_out"], 2) == 458903567.26 and round(f["main_net"], 2) == 199264529.59
    assert [t["name"] for t in f["tiers"]] == ["特大单", "大单", "小单", "散单"] and round(f["tiers"][0]["net"], 2) == 218954229.42
    assert f["main_is"] == "特大单 + 大单" and f["source"] == "sina" and f["source_name"] == "新浪财经"
    assert f["change_pct"] == 3.39 and f["quote_time"] is None and f["name"] == "易点天下"


def test_eastmoney_gives_a_very_different_number_for_the_same_stock_and_says_whose_it_is():
    f = fundflow.parse_eastmoney(em(), "301171")
    assert (f["main_in"], f["main_out"], f["main_net"]) == (539527606.0, 521574223.0, 17953383.0)       # 同一天新浪算出来是 1.99 亿
    assert [t["name"] for t in f["tiers"]] == ["超大单", "大单", "中单", "小单"] and f["tiers"][2]["net"] == -25580256.0
    assert f["source_name"] == "东方财富" and f["main_is"] == "超大单 + 大单" and f["change_pct"] is None and f["quote_time"].startswith("2026-12-02T15:11")


@pytest.mark.parametrize("fn,text", [(fundflow.parse_sina, ""), (fundflow.parse_sina, "null"), (fundflow.parse_sina, "{}"), (fundflow.parse_sina, json.dumps({"r0_in": "-", "r0_out": "1", "r1_in": "1", "r1_out": "1"})),
                                      (fundflow.parse_eastmoney, "not json"), (fundflow.parse_eastmoney, json.dumps({"data": None})), (fundflow.parse_eastmoney, em(code="000001")),
                                      (fundflow.parse_eastmoney, em(f138="-")), (fundflow.parse_eastmoney, em(f141=-1.0))])
def test_missing_or_wrong_data_is_rejected(fn, text):
    with pytest.raises(QuoteError):
        fn(text, "301171")


def test_sina_first_eastmoney_only_when_sina_is_down_and_results_are_cached(monkeypatch):
    urls = []

    def fake(url, headers, enc):
        urls.append("sina" if "sina" in url else "em:" + url.split("secid=")[1].split("&")[0])
        if "sina" in url:
            assert "sz301171" in url and headers.get("Referer")
            return SINA
        return em()

    monkeypatch.setattr(fundflow, "_http_get", fake)
    assert fundflow.get_flow("301171")["source"] == "sina" and fundflow.get_flow("301171")["source"] == "sina"
    assert urls == ["sina"]                                                                              # 第二次走缓存，也没去问备用源

    def sina_down(url, headers, enc):
        if "sina" in url:
            raise TimeoutError()
        return fake(url, headers, enc)

    monkeypatch.setattr(fundflow, "_http_get", sina_down)
    fundflow._cache.clear(); urls.clear()
    f = fundflow.get_flow("301171")
    assert f["source"] == "eastmoney" and urls == ["em:0.301171"]                                        # 深市是 0
    fundflow._cache.clear()
    assert fundflow.get_flow("301171")["source"] == "eastmoney" and urls == ["em:0.301171", "em:0.301171"]   # 新浪刚失败过，先不去敲它
    with pytest.raises(QuoteError):
        fundflow.get_flow("AAPL")


def test_unknown_stock_is_not_retried_on_the_backup_and_total_failure_is_an_error(monkeypatch):
    calls = []

    def none(url, headers, enc):
        calls.append(url)
        return "null"

    monkeypatch.setattr(fundflow, "_http_get", none)
    with pytest.raises(QuoteError) as e:
        fundflow.get_flow("301171")
    assert e.value.not_found and len(calls) == 1

    def boom(url, headers, enc):
        raise TimeoutError()

    monkeypatch.setattr(fundflow, "_http_get", boom)
    with pytest.raises(QuoteError) as e:
        fundflow.get_flow("600519")
    assert not e.value.not_found


def test_endpoint_needs_login_and_reports_errors(client, monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: SINA)
    assert anon(client, "GET", "/api/fundflow", params={"code": "301171"}).status_code == 401
    r = client.get("/api/fundflow", params={"code": "301171"})
    assert r.status_code == 200 and r.json()["source_name"] == "新浪财经" and round(r.json()["main_net"]) == 199264530 and r.headers["cache-control"] == "no-store"
    assert client.get("/api/fundflow", params={"code": "BRK-B"}).status_code == 422
    fundflow._cache.clear()
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: "null")
    assert client.get("/api/fundflow", params={"code": "301171"}).status_code == 404
    assert "fundflow?code=" in client.get("/").text


def test_assistant_tool_names_the_source_and_warns_when_the_data_is_not_todays(monkeypatch):
    monkeypatch.setattr(fundflow, "_http_get", lambda url, headers, enc: SINA)
    monkeypatch.setattr(quotes, "get_quote", lambda code: {"price": 30.49, "prev_close": 29.49, "is_today": True})
    t = agent_tools.build("alice")["get_fund_flow"].fn({"code": "301171"})
    assert (t["source"], t["main_inflow_wan"], t["main_outflow_wan"], t["main_net_wan"], t["main_direction"]) == ("新浪财经", 65816.8, 45890.4, 19926.5, "净流入")
    assert t["net_by_order_size_wan"] == {"特大单": 21895.4, "大单": -1969.0, "小单": -1644.9, "散单": -415.0}
    assert "warning" not in t and "方向相反" in t["note"] and "不等于机构" in t["note"] and "新浪财经" in t["note"]
    monkeypatch.setattr(quotes, "get_quote", lambda code: {"price": 29.0, "prev_close": 30.49, "is_today": True})     # 行情是 −4.9%，这份数据里是 +3.39%
    assert "上一个交易日" in agent_tools.build("alice")["get_fund_flow"].fn({"code": "301171"})["warning"]
