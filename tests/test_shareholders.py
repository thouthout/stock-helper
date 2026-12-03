"""股东情况：股东户数、机构持股占流通股、十大流通股东，以及「其余股东」怎么算。上游打桩，不访问网络。"""
import json
import urllib.parse

import pytest

from app import agent_tools, shareholders
from app.quotes import QuoteError
from test_auth import anon

COUNT = [{"HOLDER_NUM": 130036, "HOLDER_NUM_CHANGE": 20681, "HOLDER_NUM_RATIO": 18.9118, "INTERVAL_CHRATE": -0.93, "END_DATE": "2026-09-30 00:00:00",
          "AVG_MARKET_CAP": 130925.6, "AVG_HOLD_NUM": 5602.3, "HOLD_NOTICE_DATE": "2026-10-26 00:00:00"},
         {"HOLDER_NUM": 109355, "HOLDER_NUM_CHANGE": -22053, "HOLDER_NUM_RATIO": -16.78, "END_DATE": "2026-06-30 00:00:00"},
         {"HOLDER_NUM": None, "END_DATE": "2026-03-31 00:00:00"}, {"HOLDER_NUM": 5, "END_DATE": "bad"}]
INST = [{"REPORT_DATE": "2026-09-30 00:00:00", "ORG_TYPE": "01", "ORG_TYPE_NAME": "基金", "HOULD_NUM": 20, "FREESHARES_RATIO": 3.6504, "HOLDCHA": "减仓"},
        {"REPORT_DATE": "2026-09-30 00:00:00", "ORG_TYPE": "07", "ORG_TYPE_NAME": "其他", "HOULD_NUM": 5, "FREESHARES_RATIO": 11.9291, "HOLDCHA": "增仓"},
        {"REPORT_DATE": "2026-09-30 00:00:00", "ORG_TYPE": "00", "ORG_TYPE_NAME": "机构汇总", "HOULD_NUM": 25, "FREESHARES_RATIO": 15.5794},
        {"REPORT_DATE": "2026-06-30 00:00:00", "ORG_TYPE": "00", "ORG_TYPE_NAME": "机构汇总", "HOULD_NUM": 150, "FREESHARES_RATIO": 23.3323},
        {"REPORT_DATE": "2026-03-31 00:00:00", "ORG_TYPE": "01", "ORG_TYPE_NAME": "基金", "HOULD_NUM": 18, "FREESHARES_RATIO": 3.32}]       # 这一期没有合计行：跳过
TOP = [{"END_DATE": "2026-09-30 00:00:00", "HOLDER_RANK": 2, "HOLDER_NAME": "某投资基金有限公司", "HOLDER_TYPE": "投资公司", "IS_HOLDORG": "1", "FREE_HOLDNUM_RATIO": 3.8522, "HOLD_NUM_CHANGE": "不变"},
       {"END_DATE": "2026-09-30 00:00:00", "HOLDER_RANK": 1, "HOLDER_NAME": "张三", "HOLDER_TYPE": "个人", "IS_HOLDORG": "0", "FREE_HOLDNUM_RATIO": 3.95, "HOLD_NUM_CHANGE": "-100000"},
       {"END_DATE": "2026-06-30 00:00:00", "HOLDER_RANK": 1, "HOLDER_NAME": "旧的一期", "IS_HOLDORG": "1", "FREE_HOLDNUM_RATIO": 9.0}]
DATA = {"RPT_HOLDERNUM_DET": COUNT, "RPT_MAIN_ORGHOLD": INST, "RPT_F10_EH_FREEHOLDERS": TOP}


def stub(monkeypatch, data=DATA, calls=None):
    def fake(url, headers, enc):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if calls is not None:
            calls.append((q["reportName"][0], q["filter"][0]))
        rows = data[q["reportName"][0]]
        if isinstance(rows, Exception):
            raise rows
        return json.dumps({"result": {"data": rows} if rows else None})
    monkeypatch.setattr(shareholders, "_http_get", fake)


@pytest.fixture(autouse=True)
def clean():
    from app import main

    shareholders._cache.clear(); main._quote_hits.clear()
    yield
    shareholders._cache.clear()


def test_three_parts_are_built_and_the_rest_is_what_is_left(monkeypatch):
    calls = []
    stub(monkeypatch, calls=calls)
    r = shareholders.get("300364")
    c = r["count"]
    assert c["latest"]["holders"] == 130036 and c["latest"]["date"] == "2026-09-30" and c["latest"]["notice_date"] == "2026-10-26"
    assert [h["holders"] for h in c["history"]] == [109355, 130036]                                    # 按时间排，坏的行丢掉
    i = r["inst"]
    assert i["latest"]["free_ratio"] == 15.58 and i["latest"]["count"] == 25 and i["latest"]["partial"] is True
    assert [t["name"] for t in i["latest"]["types"]] == ["其他", "基金"]                                 # 大的在前，不含合计行
    assert [(h["date"], h["partial"]) for h in i["history"]] == [("2026-06-30", False), ("2026-09-30", True)]
    t = r["top10"]
    assert [x["name"] for x in t["rows"]] == ["张三", "某投资基金有限公司"] and t["sum_ratio"] == 7.8 and t["person_ratio"] == 3.95
    assert r["rest_ratio"] == round(100 - 15.58 - 3.95, 2)
    assert ("RPT_F10_EH_FREEHOLDERS", '(SECUCODE="300364.SZ")') in calls and ("RPT_HOLDERNUM_DET", '(SECURITY_CODE="300364")') in calls
    shareholders.get("300364")
    assert len(calls) == 3                                                                             # 第二次走缓存


def test_rest_is_not_computed_across_different_report_periods(monkeypatch):
    stub(monkeypatch, {**DATA, "RPT_MAIN_ORGHOLD": INST[3:4]})
    assert shareholders.get("300364")["rest_ratio"] is None


def test_one_part_failing_still_returns_the_others_and_is_not_cached(monkeypatch):
    calls = []
    stub(monkeypatch, {**DATA, "RPT_MAIN_ORGHOLD": ConnectionError()}, calls)
    r = shareholders.get("600519")
    assert r["inst"] is None and r["count"] and r["top10"] and r["rest_ratio"] is None
    assert ("RPT_F10_EH_FREEHOLDERS", '(SECUCODE="600519.SH")') in calls
    shareholders.get("600519")
    assert len(calls) == 6


def test_nothing_found_and_everything_failing_are_different_errors(monkeypatch):
    stub(monkeypatch, {k: [] for k in DATA})
    with pytest.raises(QuoteError) as e:
        shareholders.get("510300")
    assert e.value.not_found
    stub(monkeypatch, {k: ConnectionError() for k in DATA})
    with pytest.raises(QuoteError) as e:
        shareholders.get("300364")
    assert not e.value.not_found
    with pytest.raises(QuoteError):
        shareholders.get("sh000001")


def test_endpoint_and_page(client, monkeypatch):
    stub(monkeypatch)
    assert anon(client, "GET", "/api/shareholders", params={"code": "300364"}).status_code == 401
    r = client.get("/api/shareholders", params={"code": "300364"})
    assert r.status_code == 200 and r.json()["count"]["latest"]["holders"] == 130036
    assert client.get("/api/shareholders", params={"code": "AAPL"}).status_code == 422
    stub(monkeypatch, {k: [] for k in DATA})
    assert client.get("/api/shareholders", params={"code": "510300"}).status_code == 404
    page = client.get("/").text
    assert "shareholders?code=" in page and "没有单独的「散户占比」这个公开数据" in page


def test_assistant_tool_never_calls_the_rest_retail(monkeypatch):
    stub(monkeypatch)
    t = agent_tools.build("alice")["get_shareholders"].fn({"code": "300364"})
    assert t["holder_count"]["holders"] == 130036 and t["holder_count"]["avg_value_per_holder_wan"] == 13.1
    assert t["institutions"]["pct_of_float"] == 15.58 and t["institutions"]["only_top10_fund_holdings_disclosed_this_period"] is True
    assert t["top10_float_holders"]["individuals_pct_of_float"] == 3.95 and t["others_pct_of_float"] == 80.47
    assert "不能说成散户占比" in t["note"] and "不代表现在" in t["note"]
