"""股票管理（股票表）+ 记录按代码存储：同一天可以有多只股票各一条，记录必须挂在已添加的股票上。"""
import pytest

from conftest import BOB, CODE_A, CODE_B, NAME_A, NAME_B

pytestmark = pytest.mark.usefixtures("stocks")        # alice、bob 各有 A、B 两只股票

WIN = [{"kind": "fo", "price": 10, "shares": 1000}, {"kind": "fc", "price": 10.5, "shares": 1000}]     # +500
LOSS = [{"kind": "ro", "price": 10, "shares": 1000}, {"kind": "rc", "price": 10.3, "shares": 1000}]    # -300


def day(code, trades, **kw):
    return dict({"code": code, "open_price": 10, "close_price": 10, "open_shares": 1000,
                 "settings": {"budget_amt": 5000, "max_n": 5, "plan_lot_f": 1000, "plan_lot_r": 1000},
                 "review_note": "", "trades": trades}, **kw)


def codes(client, **kw):
    return [s["code"] for s in client.get("/api/stocks", **kw).json()["stocks"]]


# ---------------------------------------------------------------- 股票管理
def test_add_list_and_normalize(client):
    r = client.post("/api/stocks", json={"code": " aapl ", "name": "  苹果  "})
    assert r.status_code == 201
    assert r.json()["code"] == "AAPL" and r.json()["name"] == "苹果"                  # 代码转大写、去空格
    assert r.json()["days"] == 0 and r.json()["last_day"] is None
    assert sorted(codes(client)) == sorted([CODE_A, CODE_B, "AAPL"])
    assert client.post("/api/stocks", json={"code": "600519.SH", "name": "x"}).status_code == 201   # 允许点和减号
    assert client.post("/api/stocks", json={"code": "BRK-B", "name": "x"}).status_code == 201


def test_duplicate_code_is_rejected_with_existing_name(client):
    r = client.post("/api/stocks", json={"code": CODE_A, "name": "别的名字"})
    assert r.status_code == 409 and NAME_A in r.json()["detail"]
    assert client.post("/api/stocks", json={"code": CODE_A.lower(), "name": "x"}).status_code == 409   # 大小写不算新代码
    names = {s["code"]: s["name"] for s in client.get("/api/stocks").json()["stocks"]}
    assert names[CODE_A] == NAME_A                                                                  # 没被覆盖


def test_same_name_with_different_codes_is_allowed(client):
    assert client.post("/api/stocks", json={"code": "300999", "name": NAME_A}).status_code == 201


@pytest.mark.parametrize("body", [
    {"code": "", "name": "x"}, {"code": "   ", "name": "x"}, {"code": "x" * 21, "name": "x"},
    {"code": "30 0364", "name": "x"}, {"code": "中文", "name": "x"}, {"code": "-123", "name": "x"}, {"code": "A/B", "name": "x"},
    {"code": "A1", "name": ""}, {"code": "A1", "name": "   "}, {"code": "A1", "name": "x" * 51}, {"code": "A1", "name": "a\nb"},
    {"name": "x"}, {},
])
def test_invalid_stock_is_rejected(client, body):
    assert client.post("/api/stocks", json=body).status_code == 422
    assert "A1" not in codes(client)


def test_stocks_are_per_user(client):
    client.post("/api/stocks", json={"code": "ONLYA", "name": "只有A有"})
    assert "ONLYA" in codes(client) and "ONLYA" not in codes(client, auth=BOB)
    # 同一个代码，bob 可以有自己的一份（名称也可以不同）
    assert client.post("/api/stocks", json={"code": "ONLYA", "name": "bob眼里的"}, auth=BOB).status_code == 201
    assert {s["code"]: s["name"] for s in client.get("/api/stocks", auth=BOB).json()["stocks"]}["ONLYA"] == "bob眼里的"
    assert {s["code"]: s["name"] for s in client.get("/api/stocks").json()["stocks"]}["ONLYA"] == "只有A有"


def test_stock_list_has_counts_and_orders_recent_first(client):
    client.put("/api/days/2026-11-20", json=day(CODE_B, WIN))
    client.put("/api/days/2026-11-24", json=day(CODE_B, WIN + LOSS))
    client.put("/api/days/2026-11-25", json=day(CODE_A, LOSS))
    client.post("/api/stocks", json={"code": "NODATA", "name": "没记录的"})
    got = client.get("/api/stocks").json()["stocks"]
    by = {s["code"]: s for s in got}
    assert by[CODE_B]["days"] == 2 and by[CODE_B]["n_trades"] == 6 and by[CODE_B]["last_day"] == "2026-11-24"
    assert by[CODE_A]["days"] == 1 and by[CODE_A]["last_day"] == "2026-11-25"
    assert by["NODATA"]["days"] == 0 and by["NODATA"]["last_day"] is None
    order = [s["code"] for s in got]
    assert order.index(CODE_A) < order.index(CODE_B) < order.index("NODATA")                # 最近有记录的在前，没记录的垫后


# ---------------------------------------------------------------- 删除股票
def test_delete_stock_without_records(client):
    client.post("/api/stocks", json={"code": "TMP", "name": "临时"})
    assert client.delete("/api/stocks/TMP").status_code == 204
    assert "TMP" not in codes(client)
    assert client.delete("/api/stocks/TMP").status_code == 404


def test_delete_stock_with_records_needs_confirmation(client):
    client.put("/api/days/2026-11-24", json=day(CODE_A, WIN))
    client.put("/api/days/2026-11-25", json=day(CODE_A, LOSS))
    client.put("/api/days/2026-11-25", json=day(CODE_B, WIN))

    r = client.delete(f"/api/stocks/{CODE_A}")                       # 没确认：拒绝，并说明会丢什么
    assert r.status_code == 409
    assert r.json()["days"] == 2 and r.json()["n_trades"] == 4 and "永久删除" in r.json()["detail"]
    assert CODE_A in codes(client)
    assert client.get("/api/days/2026-11-24", params={"code": CODE_A}).status_code == 200       # 记录还在

    assert client.delete(f"/api/stocks/{CODE_A}", params={"with_records": "true"}).status_code == 204
    assert CODE_A not in codes(client)
    assert client.get("/api/days/2026-11-24", params={"code": CODE_A}).status_code == 404
    assert client.get("/api/days", params={"code": CODE_A}).json()["days"] == []
    assert len(client.get("/api/export.csv", params={"code": CODE_A}).content.decode("utf-8-sig").strip().splitlines()) == 1
    # 另一只股票的记录没受影响
    assert len(client.get("/api/days/2026-11-25", params={"code": CODE_B}).json()["trades"]) == 2


def test_delete_stock_only_touches_my_own(client):
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN))
    client.put("/api/days/2026-11-25", auth=BOB, json=day(CODE_A, LOSS))
    assert client.delete(f"/api/stocks/{CODE_A}", params={"with_records": "true"}).status_code == 204
    assert CODE_A in codes(client, auth=BOB)
    assert len(client.get("/api/days/2026-11-25", auth=BOB, params={"code": CODE_A}).json()["trades"]) == 2
    assert client.delete("/api/stocks/NOPE", auth=BOB).status_code == 404
    assert client.delete(f"/api/stocks/{CODE_A}", auth=BOB, params={"with_records": "true"}).status_code == 204


def test_readding_a_deleted_stock_starts_empty(client):
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN))
    client.delete(f"/api/stocks/{CODE_A}", params={"with_records": "true"})
    client.post("/api/stocks", json={"code": CODE_A, "name": "新名字"})
    assert client.get("/api/days", params={"code": CODE_A}).json()["days"] == []
    s = {x["code"]: x for x in client.get("/api/stocks").json()["stocks"]}[CODE_A]
    assert s["name"] == "新名字" and s["days"] == 0


# ---------------------------------------------------------------- 记录按代码存、必须挂在已添加的股票上
def test_record_requires_an_added_stock(client):
    r = client.put("/api/days/2026-11-25", json=day("999999", WIN))
    assert r.status_code == 422 and "股票管理" in r.json()["detail"]
    assert client.get("/api/days").json()["days"] == []
    # bob 没有的股票，即使 alice 有也不行
    client.post("/api/stocks", json={"code": "ONLYA", "name": "x"})
    assert client.put("/api/days/2026-11-25", auth=BOB, json=day("ONLYA", WIN)).status_code == 422


def test_record_carries_code_and_name_and_follows_the_stock(client):
    r = client.put("/api/days/2026-11-25", json=day(CODE_A, WIN)).json()
    assert r["code"] == CODE_A and r["name"] == NAME_A
    assert "symbol" not in r
    row = client.get("/api/days", params={"code": CODE_A}).json()["days"][0]
    assert row["code"] == CODE_A and row["name"] == NAME_A


def test_same_day_two_stocks_are_independent(client):
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN))
    client.put("/api/days/2026-11-25", json=day(CODE_B, LOSS))
    a = client.get("/api/days/2026-11-25", params={"code": CODE_A}).json()
    b = client.get("/api/days/2026-11-25", params={"code": CODE_B}).json()
    assert a["analysis"]["pnl"] == 500.0 and b["analysis"]["pnl"] == -300.0
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN[:1]))                 # 覆盖保存只动自己那只
    assert len(client.get("/api/days/2026-11-25", params={"code": CODE_A}).json()["trades"]) == 1
    assert len(client.get("/api/days/2026-11-25", params={"code": CODE_B}).json()["trades"]) == 2


def test_list_stats_and_csv_filter_by_code_or_cover_all(client):
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN))
    client.put("/api/days/2026-11-25", json=day(CODE_B, LOSS))
    client.put("/api/days/2026-11-24", json=day(CODE_A, WIN))

    assert len(client.get("/api/days").json()["days"]) == 3
    assert [d["code"] for d in client.get("/api/days", params={"code": CODE_B}).json()["days"]] == [CODE_B]
    allst = client.get("/api/stats").json()
    assert allst["total_pnl"] == 700.0 and allst["n_legs"] == 3 and allst["records"] == 3 and allst["days"] == 2
    assert [p["cum"] for p in allst["series"]] == [500.0, 700.0]                     # 同一天两只股票合并成一个点
    assert client.get("/api/stats", params={"code": CODE_A}).json()["total_pnl"] == 1000.0
    assert client.get("/api/stats", params={"code": CODE_B}).json()["total_pnl"] == -300.0

    csv_all = client.get("/api/export.csv").content.decode("utf-8-sig").strip().splitlines()
    csv_b = client.get("/api/export.csv", params={"code": CODE_B}).content.decode("utf-8-sig").strip().splitlines()
    assert csv_all[0] == "日期,股票代码,股票名称,序号,类型,成交价,股数,成交时间,备注"
    assert len(csv_all) == 1 + 6 and len(csv_b) == 1 + 2
    assert all(f"{CODE_B},{NAME_B}," in l for l in csv_b[1:])                        # 每行都带代码和名称


def test_delete_one_stock_day_keeps_the_other(client):
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN))
    client.put("/api/days/2026-11-25", json=day(CODE_B, LOSS))
    assert client.delete("/api/days/2026-11-25", params={"code": CODE_A}).status_code == 204
    assert client.get("/api/days/2026-11-25", params={"code": CODE_A}).status_code == 404
    assert len(client.get("/api/days/2026-11-25", params={"code": CODE_B}).json()["trades"]) == 2
    assert client.delete("/api/days/2026-11-25", params={"code": CODE_A}).status_code == 404
    assert CODE_A in codes(client)                                                   # 删某一天不会删股票


def test_records_are_per_user_even_for_the_same_code(client):
    client.put("/api/days/2026-11-25", json=day(CODE_A, WIN))
    assert client.get("/api/days", auth=BOB).json()["days"] == []
    client.put("/api/days/2026-11-25", auth=BOB, json=day(CODE_A, LOSS))
    assert client.get("/api/stats").json()["total_pnl"] == 500.0
    assert client.get("/api/stats", auth=BOB).json()["total_pnl"] == -300.0


@pytest.mark.parametrize("bad", ["", "   ", "x" * 51, "a\nb", "a\x00b", "tab\there"])
def test_invalid_code_is_rejected_on_record_endpoints(client, bad):
    assert client.put("/api/days/2026-11-25", json=day(bad, WIN)).status_code == 422
    assert client.get("/api/days/2026-11-25", params={"code": bad}).status_code == 422
    assert client.delete("/api/days/2026-11-25", params={"code": bad}).status_code == 422
    assert client.get("/api/stats", params={"code": bad}).status_code == 422


def test_code_is_required_for_single_day_access_and_write(client):
    assert client.get("/api/days/2026-11-25").status_code == 422
    assert client.delete("/api/days/2026-11-25").status_code == 422
    body = day(CODE_A, WIN)
    del body["code"]
    assert client.put("/api/days/2026-11-25", json=body).status_code == 422
    assert client.put("/api/days/2026-11-25", json=dict(day(CODE_A, WIN), symbol="x")).status_code == 200   # 多余字段忽略


# ---------------------------------------------------------------- 添加前先到行情里查：查得到才让加
TENCENT_OK = 'v_sz002436="51~兴森科技~002436~15.20~15.00~15.10~1000~~~~~~~~~~~~~~~~~~~~~~~~20261126142600~0.20~1.33~15.40~14.90~~1000~1520~1.10~";\n'


@pytest.fixture
def real_lookup(monkeypatch):
    """换回真正的查询逻辑，只把上游 HTTP 打桩。"""
    import conftest
    from app import main, quotes

    monkeypatch.setattr(main, "_resolve_stock", conftest.REAL_RESOLVE)
    for d in (quotes._cache, quotes._down_until, main._quote_hits):
        d.clear()
    calls = []

    def use(fn):
        def fake(url, headers, enc):
            calls.append(url)
            return fn(url)
        monkeypatch.setattr(quotes, "_http_get", fake)
        return calls
    yield use
    for d in (quotes._cache, quotes._down_until, main._quote_hits):
        d.clear()


def test_add_uses_the_official_name_found_by_code_not_what_the_client_typed(client, real_lookup):
    real_lookup(lambda url: TENCENT_OK)
    r = client.post("/api/stocks", json={"code": "002436", "name": "乱填的名字"})
    assert r.status_code == 201 and r.json()["name"] == "兴森科技"
    assert client.post("/api/stocks", json={"code": "002436"}, auth=BOB).json()["name"] == "兴森科技"      # 名称可以不传


def test_code_that_cannot_be_found_is_not_added(client, real_lookup):
    real_lookup(lambda url: 'v_pv_none_match="1";\n')
    r = client.post("/api/stocks", json={"code": "301171", "name": "随便写"})
    assert r.status_code == 404 and "没有查到" in r.json()["detail"]
    assert "301171" not in codes(client)


def test_non_a_share_codes_are_rejected_without_asking_upstream(client, real_lookup):
    calls = real_lookup(lambda url: TENCENT_OK)
    for bad in ("AAPL", "600519.SH", "12345", "700000"):
        r = client.post("/api/stocks", json={"code": bad, "name": "x"})
        assert r.status_code == 422 and "6 位" in r.json()["detail"], bad
    assert calls == [] and sorted(codes(client)) == sorted([CODE_A, CODE_B])


def test_when_quote_sources_are_down_nothing_is_added(client, real_lookup):
    def boom(url):
        raise TimeoutError()
    real_lookup(boom)
    r = client.post("/api/stocks", json={"code": "002436"})
    assert r.status_code == 502 and "稍后再试" in r.json()["detail"]
    assert "002436" not in codes(client)


def test_duplicate_is_reported_before_any_lookup(client, real_lookup):
    calls = real_lookup(lambda url: TENCENT_OK)
    assert client.post("/api/stocks", json={"code": CODE_A}).status_code == 409
    assert calls == []


# ---------------------------------------------------------------- 搜索：按代码 / 名称 / 拼音首字母
HINT = ('v_hint="sz~002436~\\u5174\\u68ee\\u79d1\\u6280~xskj~GP-A^us~cnet.oq~\\u4e2d\\u7f51\\u8f7d\\u7ebf~zwzx~GP'
        '^hk~00700~\\u817e\\u8baf\\u63a7\\u80a1~txkg~GP^sh~510300~\\u6caa\\u6df1300ETF~hs300etf~ETF^sz~002436~\\u91cd\\u590d~cf~GP-A"')


@pytest.fixture
def hint(monkeypatch):
    from app import main, quotes, search

    search._cache.clear(); main._quote_hits.clear()
    urls = []

    def use(text):
        def fake(url, headers, enc):
            urls.append(url)
            if isinstance(text, Exception):
                raise text
            return text
        monkeypatch.setattr(quotes, "_http_get", fake)
        search._cache.clear()
        return urls
    yield use
    search._cache.clear(); main._quote_hits.clear()


def test_search_keeps_only_a_shares_and_etfs_and_marks_added_ones(client, hint):
    urls = hint(HINT)
    client.post("/api/stocks", json={"code": "510300", "name": "沪深300ETF"})
    r = client.get("/api/stocks/search", params={"q": " 兴森 "})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["results"] == [                                                           # 美股、港股、重复的都不给选
        {"code": "002436", "name": "兴森科技", "market": "深市", "added": False},
        {"code": "510300", "name": "沪深300ETF", "market": "沪市", "added": True}]
    assert client.get("/api/stocks/search", params={"q": "兴森"}, auth=BOB).json()["results"][1]["added"] is False   # 别人加过不算
    assert len(urls) == 1 and "q=%E5%85%B4%E6%A3%AE" in urls[0]                               # 同一个词走缓存；中文做了 URL 编码


def test_search_with_no_match_returns_empty_list(client, hint):
    hint('v_hint="N";')
    assert client.get("/api/stocks/search", params={"q": "qqqqzz"}).json()["results"] == []


@pytest.mark.parametrize("q", ["a b&c=1", "../x", "300364;", "x" * 21, "?", "中文%"])
def test_search_rejects_odd_characters_without_calling_upstream(client, hint, q):
    urls = hint(HINT)
    assert client.get("/api/stocks/search", params={"q": q}).status_code == 422
    assert urls == []


def test_search_errors_login_and_rate_limit(client, hint, monkeypatch):
    from app import main
    from test_auth import anon

    assert anon(client, "GET", "/api/stocks/search", params={"q": "兴森"}).status_code == 401
    hint(TimeoutError())
    r = client.get("/api/stocks/search", params={"q": "兴森"})
    assert r.status_code == 502 and "稍后再试" in r.json()["detail"]
    hint("garbage")
    assert client.get("/api/stocks/search", params={"q": "兴森"}).status_code == 502
    hint(HINT)
    monkeypatch.setattr(main, "QUOTE_LIMIT", 0)
    assert client.get("/api/stocks/search", params={"q": "兴森"}).status_code == 429


def test_stocks_page_has_a_search_box_and_no_free_text_name_field(client):
    t = client.get("/stocks.html").text
    assert 'id="q"' in t and "api/stocks/search" in t and 'id="name"' not in t and "不能手填" in t
