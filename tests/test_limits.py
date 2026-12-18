"""今日涨停 / 跌停列表：解析、缺行时多取几次取并集、缓存、接口和页面入口。上游全部打桩，不访问网络。"""
import json

import pytest

from app import limits
from app.quotes import QuoteError
from test_auth import anon

UP = {"c": "002045", "m": 0, "n": "国光电器", "p": 13460, "zdp": 9.967320442199707, "amount": 468379008, "ltsz": 7562270591.72,
      "hs": 6.193629264831543, "lbc": 3, "fbt": 92500, "lbt": 93105, "fund": 347194696, "zbc": 2, "hybk": "消费电子", "zttj": {"days": 9, "ct": 5}}
UP2 = dict(UP, c="600001", n="首板股", lbc=1, fbt=100200, zbc=0, zttj={"days": 1, "ct": 1})
UP3 = dict(UP, c="300002", n="三板早封", lbc=3, fbt=92501)
DOWN = {"c": "002269", "m": 0, "n": "美邦服饰", "p": 930, "zdp": -9.70873737335205, "amount": 114908161, "ltsz": 2179668039.75,
        "hs": 5.135222911834717, "fund": 13268735, "lbt": 105457, "fba": 22385006, "days": 2, "oc": 1, "hybk": "服装家纺"}
FENBU = json.dumps({"data": {"qdate": 20261218, "fenbu": [{"11": 3}, {"-11": 1}]}})


def pool(rows, tc=None):
    return json.dumps({"rc": 0, "data": {"tc": len(rows) if tc is None else tc, "qdate": 20261218, "pool": rows}})


@pytest.fixture(autouse=True)
def fresh():
    from app import main

    limits._cache.clear(); main._quote_hits.clear()
    yield
    limits._cache.clear()


def test_rows_are_parsed_into_plain_units():
    rows, total, date = limits.parse_pool(pool([UP, {"c": "bad"}, dict(UP, c="000001", p=0)]), "up")
    assert (total, date) == (3, "20261218") and len(rows) == 1                                     # 代码或价格不对的行丢掉
    assert rows[0] == {"code": "002045", "name": "国光电器", "price": 13.46, "pct": 9.97, "amount_yi": 4.68, "float_mcap_yi": 75.62,
                       "turnover": 6.19, "seal_yi": 3.47, "last_time": "09:31:05", "industry": "消费电子",
                       "boards": 3, "first_time": "09:25:00", "opens": 2, "stat": "9 天 5 板"}
    d = limits.parse_pool(pool([DOWN]), "down")[0][0]
    assert (d["boards"], d["opens"], d["first_time"], d["stat"], d["pct"], d["price"], d["last_time"]) == (2, 1, None, None, -9.71, 0.93, "10:54:57")
    assert limits.parse_pool(json.dumps({"rc": 102, "data": None}), "up") == ([], 0, "")           # 非交易日 / 日期不对：空
    with pytest.raises(QuoteError):
        limits.parse_pool("<html>", "up")


def test_missing_rows_are_refetched_and_merged_and_the_list_is_sorted(monkeypatch):
    calls = []
    answers = [pool([UP2, UP], tc=3), pool([UP3, UP2], tc=3)]

    def fake(url, headers, enc):
        calls.append(url)
        if "ZDFenBu" in url:
            return FENBU
        assert "date=20261218" in url and "getTopicZTPool" in url and headers["Referer"]
        return answers[min(len([u for u in calls if "Pool" in u]) - 1, 1)]

    monkeypatch.setattr(limits, "_http_get", fake)
    r = limits.get("up")
    assert len([u for u in calls if "Pool" in u]) == 2                                             # 第一次少一只：再取一次，凑齐就停
    assert (r["date"], r["total"], r["missing"]) == ("2026-12-18", 3, 0)
    assert [x["code"] for x in r["items"]] == ["002045", "300002", "600001"]                       # 连板多的在前；同是 3 板，先封板的在前
    limits.get("up")
    assert len([u for u in calls if "Pool" in u]) == 2                                             # 缓存


def test_still_missing_after_three_tries_is_reported_not_hidden(monkeypatch):
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        return FENBU if "ZDFenBu" in url else pool([DOWN], tc=4)

    monkeypatch.setattr(limits, "_http_get", fake)
    r = limits.get("down")
    assert len([u for u in calls if "getTopicDTPool" in u]) == 3 and (r["total"], len(r["items"]), r["missing"]) == (4, 1, 3)
    assert len([u for u in calls if "ZDFenBu" in u]) == 1


def test_upstream_failures_become_a_readable_error(monkeypatch):
    def down(url, headers, enc):
        raise ConnectionError()

    monkeypatch.setattr(limits, "_http_get", down)
    with pytest.raises(QuoteError):
        limits.get("up")
    with pytest.raises(QuoteError):
        limits.get("sideways")


def test_endpoint_needs_login_validates_kind_and_reports_upstream_trouble(client, monkeypatch):
    assert anon(client, "GET", "/api/limits").status_code == 401
    monkeypatch.setattr(limits, "_http_get", lambda url, h, e: FENBU if "ZDFenBu" in url else pool([UP] if "ZTPool" in url else [DOWN]))
    r = client.get("/api/limits")
    assert r.status_code == 200 and r.json()["kind"] == "up" and r.json()["items"][0]["code"] == "002045"
    assert client.get("/api/limits?kind=down").json()["items"][0]["name"] == "美邦服饰"
    assert client.get("/api/limits?kind=x").status_code == 422
    limits._cache.clear()

    def boom(url, h, e):
        raise ConnectionError()

    monkeypatch.setattr(limits, "_http_get", boom)
    assert client.get("/api/limits").status_code == 502


def test_pages_link_the_counts_to_the_list(client):
    home, page = client.get("/").text, client.get("/stocks.html").text
    assert 'href="stocks.html?limit=up"' in home and 'href="stocks.html?limit=down"' in home
    assert 'id="limits"' in page and "api/limits?kind=" in page and "不是买卖建议" in page
