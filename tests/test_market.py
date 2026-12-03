"""大盘成交额：解析、放量缩量的计算、估全天、涨跌家数、缓存、接口。上游全部打桩，不访问网络。"""
import json

import pytest

from app import market
from app.quotes import QuoteError
from test_auth import anon


def days(sym, today, prev, date="20261127"):
    return json.dumps({"code": 0, "data": {sym: {"data": [{"date": date, "data": today}, {"date": "20261126", "data": prev}]}}})


PREV = ["0930 10 1 100", "1000 10 5 2000", "1054 10 9 3000", "1130 10 12 4000", "1500 10 20 6000", "1505 10 21 6100"]
RANK = 'v_bkqtRank_A_sh="Rank_A_sh~Rank_A_sh~1738~62~519~2319~92";\nv_bkqtRank_A_sz="Rank_A_sz~Rank_A_sz~2433~65~407~2905~53";\n'


@pytest.fixture(autouse=True)
def clean():
    from app import main

    market._cache.clear(); main._quote_hits.clear()
    yield
    market._cache.clear()


def test_compares_with_yesterday_at_the_same_minute_and_scales_the_full_day():
    p = market.parse_days(days("sh000001", ["0930 10 1 150", "1054 10 9 3300"], PREV), "sh000001")
    assert p == {"date": "20261127", "hm": "1054", "amount": 3300.0, "prev_same": 3000.0, "prev_full": 6000.0}     # 15:00 以后的盘后成交不算进昨天全天
    m = market.build([p, dict(p, amount=4400.0, prev_same=4000.0, prev_full=8000.0)], None)
    assert (m["date"], m["time"], m["closed"]) == ("2026-11-27", "10:54", False)
    assert m["amount"] == 7700 and m["diff"] == 700 and m["prev_full"] == 14000
    assert m["est_full"] == 15400 and m["est_diff"] == 1400 and m["breadth"] is None                                # 14000 × 7700 ÷ 7000


def test_no_estimate_in_the_first_minutes_and_after_close_the_day_is_final():
    early = market.parse_days(days("sh000001", ["0931 10 1 150"], PREV), "sh000001")
    m = market.build([early], None)
    assert m["est_full"] is None and m["est_diff"] is None and m["diff"] == 50
    done = market.parse_days(days("sh000001", ["1459 10 1 5000", "1500 10 9 5400", "1507 10 9 5500"], PREV), "sh000001")
    m = market.build([done], None)
    assert m["closed"] and m["amount"] == 5400 and m["est_full"] == 5400 and m["est_diff"] == -600 and m["diff"] == -600


def test_breadth_adds_both_markets_and_bad_text_gives_none():
    assert market.parse_breadth(RANK) == {"up": 4171, "flat": 127, "down": 926}
    assert market.parse_breadth("") is None and market.parse_breadth('v_x="a~b~c";') is None
    assert market.parse_breadth(RANK.split("\n")[0]) is None                                                        # 只有一个市场：不拿半份数据充数


@pytest.mark.parametrize("text", ["", "not json", "{}", days("sh000001", [], PREV), days("sh000001", ["0931 10 1 -5"], PREV), days("sh000001", ["0931 10 1 5"], PREV, date="bad")])
def test_bad_data_is_rejected(text):
    with pytest.raises(QuoteError):
        market.parse_days(text, "sh000001")


def test_two_markets_on_different_days_are_not_mixed():
    a = market.parse_days(days("sh000001", ["1054 10 9 3300"], PREV), "sh000001")
    with pytest.raises(QuoteError):
        market.build([a, dict(a, date="20261126")], None)


def test_endpoint_needs_login_caches_and_survives_missing_breadth(client, monkeypatch):
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        if "bkqtRank" in url:
            raise TimeoutError()
        sym = "sh000001" if "sh000001" in url else "sz399001"
        return days(sym, ["1054 10 9 3300"], PREV)

    monkeypatch.setattr(market, "_http_get", fake)
    assert anon(client, "GET", "/api/market").status_code == 401
    r = client.get("/api/market")
    assert r.status_code == 200 and r.json()["amount"] == 6600 and r.json()["breadth"] is None and r.headers["cache-control"] == "no-store"
    client.get("/api/market")
    assert len(calls) == 5                                                                                           # 第二次走缓存


def test_endpoint_reports_upstream_failure_as_502_and_shares_the_rate_limit(client, monkeypatch):
    from app import main

    def boom(url, headers, enc):
        raise TimeoutError()

    monkeypatch.setattr(market, "_http_get", boom)
    assert client.get("/api/market").status_code == 502
    monkeypatch.setattr(main, "QUOTE_LIMIT", 1)
    assert client.get("/api/market").status_code == 429


IDX_TEXT = ('v_sh000001="1~上证指数~000001~3486.76~3476.88~3482.38~1~' + "~".join(["0"] * 24) + '~9.88~0.28~x";\n'
            'v_sz399006="51~创业板指~399006~2272.72~2189.82~2200~1~' + "~".join(["0"] * 24) + '~82.90~3.79~x";\n'
            'v_bad="1~坏的~000000~abc";\n')


def test_indexes_are_parsed_and_bad_rows_are_skipped():
    assert market.parse_indexes(IDX_TEXT) == [
        {"name": "上证指数", "code": "000001", "sym": "sh000001", "price": 3486.76, "chg": 9.88, "pct": 0.28},
        {"name": "创业板指", "code": "399006", "sym": "sz399006", "price": 2272.72, "chg": 82.90, "pct": 3.79}]
    assert market.parse_indexes("") == []


def test_endpoint_includes_indexes_and_still_works_without_them(client, monkeypatch):
    def fake(url, headers, enc):
        if "bkqtRank" in url:
            return RANK
        if "qt.gtimg.cn" in url:
            return IDX_TEXT
        return days("sh000001" if "sh000001" in url else "sz399001", ["1054 10 9 3300"], PREV)

    monkeypatch.setattr(market, "_http_get", fake)
    j = client.get("/api/market").json()
    assert [x["name"] for x in j["indexes"]] == ["上证指数", "创业板指"] and j["breadth"]["up"] == 4171
    market._cache.clear()

    def no_idx(url, headers, enc):
        if "qt.gtimg.cn" in url:
            raise TimeoutError()
        return fake(url, headers, enc)

    monkeypatch.setattr(market, "_http_get", no_idx)
    j = client.get("/api/market").json()
    assert j["indexes"] == [] and j["amount"] == 6600


FENBU = json.dumps({"rc": 0, "data": {"qdate": 20261127, "fenbu": [{"-1": 333}, {"-11": 3}, {"0": 84}, {"10": 121}, {"11": 92}]}})


def test_limit_up_and_down_counts_come_from_the_distribution_and_must_be_the_same_day():
    assert market.parse_limits(FENBU, "20261127") == {"up": 92, "down": 3}
    assert market.parse_limits(FENBU, "20261128") is None                          # 不是同一个交易日：不要
    assert market.parse_limits("", "20261127") is None and market.parse_limits('{"data":{"qdate":20261127,"fenbu":[{"11":1}]}}', "20261127") is None


def test_endpoint_includes_limits_and_survives_without_them(client, monkeypatch):
    def fake(url, headers, enc):
        if "eastmoney" in url:
            assert headers.get("Referer")
            return FENBU
        if "bkqtRank" in url:
            return RANK
        if "qt.gtimg.cn" in url:
            return IDX_TEXT
        return days("sh000001" if "sh000001" in url else "sz399001", ["1054 10 9 3300"], PREV)

    monkeypatch.setattr(market, "_http_get", fake)
    assert client.get("/api/market").json()["limits"] == {"up": 92, "down": 3}
    market._cache.clear()

    def no_em(url, headers, enc):
        if "eastmoney" in url:
            raise TimeoutError()
        return fake(url, headers, enc)

    monkeypatch.setattr(market, "_http_get", no_em)
    j = client.get("/api/market").json()
    assert j["limits"] is None and j["amount"] == 6600
