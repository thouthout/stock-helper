"""我的持仓：统一的写入口（手动 / 导入 / 识别共用）、逐行校验、批量行情、现金、按账号隔离。行情全部打桩，不访问网络。"""
from datetime import datetime

import pytest

from app import holdings, quotes
from conftest import BOB
from test_auth import anon

NAMES = {"300364": "中文在线", "600519": "贵州茅台", "510300": "沪深300ETF"}


def q(code, price=10.0, prev=9.5):
    return {"code": code, "name": NAMES[code], "price": price, "prev_close": prev, "open": prev, "high": price, "low": prev,
            "quote_time": "2026-11-30T10:00:00+08:00", "is_today": True, "closed": False}


@pytest.fixture(autouse=True)
def fake_quotes(monkeypatch):
    calls = []

    def get_quotes(codes, now=None):
        calls.append(list(codes))
        return {c: q(c) for c in codes if c in NAMES}

    monkeypatch.setattr(quotes, "get_quotes", get_quotes)
    return calls


def apply(client, items, **kw):
    body = dict({"items": items}, **{k: v for k, v in kw.items() if k in ("mode", "source", "dry_run")})
    return client.post("/api/holdings/apply", json=body, **{k: v for k, v in kw.items() if k == "auth"})


# ---------------------------------------------------------------- 逐行校验（纯函数）
def test_check_items_normalizes_values_and_explains_each_bad_row():
    rows = holdings.check_items([
        {"code": " sz300364 ", "shares": "1,000", "cost_price": "22.38"},
        {"code": "600519.SH", "shares": 100.0, "cost_price": 1500},
        {"code": "AAPL", "shares": 10, "cost_price": 1},
        {"code": "510300", "shares": 0, "cost_price": 4},
        {"code": "510300", "shares": 100, "cost_price": "4.12345"},
        {"code": "300364", "shares": 5, "cost_price": 1},
        "not a row",
    ])
    assert [(r["code"], r["shares"], r["cost_price"], r["error"]) for r in rows[:2]] == [("300364", 1000, "22.3800", None), ("600519", 100, "1500.0000", None)]
    assert "代码不对" in rows[2]["error"] and "持股数不对" in rows[3]["error"] and "成本价不对" in rows[4]["error"]
    assert "第 1 行" in rows[5]["error"] and rows[6]["error"] and [r["row"] for r in rows] == [1, 2, 3, 4, 5, 6, 7]
    assert holdings.check_items([{"code": "300364", "shares": 100, "cost_price": "-1.5"}])[0]["error"] is None        # 摊薄成本可以是负数
    assert holdings.check_items([{"code": "300364", "shares": True, "cost_price": 1}])[0]["error"]


# ---------------------------------------------------------------- 写入口
def test_manual_add_then_edit_uses_the_official_name(client):
    r = apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38", "name": "乱填的名字"}])
    assert r.status_code == 200 and r.json()["written"] == 1
    h = r.json()["holdings"]
    assert [(x["code"], x["name"], x["shares"], x["cost_price"], x["source"]) for x in h] == [("300364", "中文在线", 1000, 22.38, "manual")]
    apply(client, [{"code": "300364", "shares": 1500, "cost_price": "21.9"}])                     # 同一只再保存 = 修改
    apply(client, [{"code": "600519", "shares": 100, "cost_price": "1500"}])
    got = client.get("/api/holdings").json()
    assert [(x["code"], x["shares"], x["cost_price"]) for x in got["holdings"]] == [("300364", 1500, 21.9), ("600519", 100, 1500.0)] and got["cash"] is None


def test_one_bad_row_blocks_the_whole_batch_and_says_which(client):
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}])
    r = apply(client, [{"code": "600519", "shares": 100, "cost_price": "1500"}, {"code": "000001", "shares": 100, "cost_price": "10"}, {"code": "510300", "shares": -1, "cost_price": "4"}])
    assert r.status_code == 422 and "第 2 行" in r.json()["detail"] and "另有 1 行" in r.json()["detail"]
    assert [x["error"] is None for x in r.json()["rows"]] == [True, False, False] and "没有查到" in r.json()["rows"][1]["error"]
    assert [x["code"] for x in client.get("/api/holdings").json()["holdings"]] == ["300364"]         # 一行都没写进去


def test_dry_run_previews_without_writing_and_replace_swaps_everything(client):
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}])
    items = [{"code": "600519", "shares": "100", "cost_price": "1500"}, {"code": "510300", "shares": "2,000", "cost_price": "4.1"}]
    pre = apply(client, items, mode="replace", source="import", dry_run=True)
    assert pre.status_code == 200 and pre.json()["ok"] and pre.json()["written"] == 0
    assert [(x["code"], x["name"], x["shares"]) for x in pre.json()["rows"]] == [("600519", "贵州茅台", 100), ("510300", "沪深300ETF", 2000)]
    assert [x["code"] for x in client.get("/api/holdings").json()["holdings"]] == ["300364"]         # 预览不动数据
    bad = apply(client, [{"code": "999999", "shares": 1, "cost_price": 1}], dry_run=True)
    assert bad.status_code == 200 and not bad.json()["ok"]
    done = apply(client, items, mode="replace", source="import")
    assert sorted((x["code"], x["source"]) for x in done.json()["holdings"]) == [("510300", "import"), ("600519", "import")]
    assert apply(client, [], mode="merge").status_code == 422
    assert apply(client, [], mode="replace").json()["holdings"] == []                                  # 整体替换成空 = 清仓
    assert apply(client, items, source="scan").status_code == 422 and apply(client, [{}] * 301).status_code == 422


def test_quote_failure_does_not_write(client, monkeypatch):
    def boom(codes, now=None):
        raise quotes.QuoteError("行情暂时取不到，请稍后再试")

    monkeypatch.setattr(quotes, "get_quotes", boom)
    assert apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}]).status_code == 502
    assert client.get("/api/holdings").json()["holdings"] == []


def test_delete_cash_and_isolation_between_accounts(client):
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}])
    apply(client, [{"code": "600519", "shares": 100, "cost_price": "1500"}], auth=BOB)
    assert [x["code"] for x in client.get("/api/holdings", auth=BOB).json()["holdings"]] == ["600519"]
    assert client.delete("/api/holdings/600519").status_code == 404                                    # 别人的删不到
    assert client.put("/api/holdings/cash", json={"cash": "50000.5"}).json() == {"cash": 50000.5}
    assert client.get("/api/holdings").json()["cash"] == 50000.5 and client.get("/api/holdings", auth=BOB).json()["cash"] is None
    assert client.put("/api/holdings/cash", json={"cash": "-1"}).status_code == 422
    assert client.put("/api/holdings/cash", json={"cash": None}).json() == {"cash": None}
    assert client.delete("/api/holdings/300364").status_code == 204 and client.get("/api/holdings").json()["holdings"] == []


def test_quotes_endpoint_asks_for_all_holdings_in_one_call(client, fake_quotes):
    assert client.get("/api/holdings/quotes").json() == {"quotes": {}} and fake_quotes == []           # 没持仓：不去问行情
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}, {"code": "600519", "shares": 100, "cost_price": "1500"}])
    fake_quotes.clear()
    j = client.get("/api/holdings/quotes").json()["quotes"]
    assert sorted(j) == ["300364", "600519"] and j["300364"]["price"] == 10.0 and j["300364"]["prev_close"] == 9.5 and len(fake_quotes) == 1


def test_needs_login_and_page_is_served(client):
    for m, p in (("GET", "/api/holdings"), ("GET", "/api/holdings/quotes"), ("POST", "/api/holdings/apply"), ("GET", "/holdings.html")):
        assert anon(client, m, p).status_code == 401
    r = client.get("/holdings.html")
    assert r.status_code == 200 and "api/holdings/apply" in r.text and "不是投资建议" in r.text
    assert "holdings.html" in client.get("/nav.js").text and "我的持仓" in client.get("/nav.js").text


# ---------------------------------------------------------------- 批量行情解析
def test_batch_parse_skips_unknown_codes_and_shares_the_cache(monkeypatch):
    def line(sym, name, price):
        f = ["51", name, sym[2:], str(price), "9.5", "9.6"] + ["0"] * 24 + ["20261130100000", "0.5", "5.2", "10.2", "9.4"] + ["0"] * 20
        return f'v_{sym}="' + "~".join(f) + '";\n'

    urls = []

    def fake(url, headers, enc):
        urls.append(url)
        return line("sz300364", "中文在线", 10.0) + 'v_pv_none_match="1";\n' + line("sh600519", "贵州茅台", 1500.0)

    monkeypatch.undo()                                   # 这一条要测真的 get_quotes
    monkeypatch.setattr(quotes, "_http_get", fake)
    quotes._cache.clear()
    now = datetime(2026, 11, 30, 10, 0, 5, tzinfo=quotes.CN)
    got = quotes.get_quotes(["300364", "000001", "600519", "300364", "bad"], now)
    assert sorted(got) == ["300364", "600519"] and got["600519"]["price"] == 1500.0 and got["300364"]["name"] == "中文在线"
    assert len(urls) == 1 and "sz300364,sz000001,sh600519" in urls[0]
    quotes.get_quotes(["300364", "600519"], now)
    assert len(urls) == 1                                # 第二次全走缓存
    quotes._cache.clear()


# ---------------------------------------------------------------- 和股票管理是同一套数据
def stock_rows(client, **kw):
    return {s["code"]: s for s in client.get("/api/stocks", **kw).json()["stocks"]}


def test_a_new_holding_is_also_added_to_the_stock_list(client):
    assert stock_rows(client) == {}
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}])
    s = stock_rows(client)
    assert s["300364"]["name"] == "中文在线" and s["300364"]["held_shares"] == 1000 and s["300364"]["days"] == 0
    assert stock_rows(client, auth=BOB) == {}                                                          # 只加到自己名下
    assert client.put("/api/days/2026-11-30", json={"code": "300364", "open_shares": 1000, "trades": []}).status_code == 200   # 加进来就能在做T助手里用


def test_an_existing_stock_keeps_its_name_and_shows_the_holding(client):
    client.post("/api/stocks", json={"code": "600519", "name": "茅台（自己加的）"})
    assert stock_rows(client)["600519"]["held_shares"] == 0
    apply(client, [{"code": "600519", "shares": 100, "cost_price": "1500"}])
    assert stock_rows(client)["600519"]["name"] == "茅台（自己加的）" and stock_rows(client)["600519"]["held_shares"] == 100
    assert client.get("/api/holdings").json()["holdings"][0]["name"] == "茅台（自己加的）"              # 名称只有股票表这一份


def test_a_held_stock_cannot_be_deleted_until_the_holding_is_removed(client):
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}])
    r = client.delete("/api/stocks/300364")
    assert r.status_code == 400 and "我的持仓" in r.json()["detail"] and "1000" in r.json()["detail"]
    assert client.delete("/api/stocks/300364?with_records=true").status_code == 400
    assert client.delete("/api/holdings/300364").status_code == 204
    assert "300364" in stock_rows(client) and stock_rows(client)["300364"]["held_shares"] == 0          # 去掉持仓，股票还在
    assert client.delete("/api/stocks/300364").status_code == 204


def test_replacing_holdings_leaves_the_stock_list_alone(client):
    apply(client, [{"code": "300364", "shares": 1000, "cost_price": "22.38"}])
    apply(client, [{"code": "600519", "shares": 100, "cost_price": "1500"}], mode="replace", source="import")
    s = stock_rows(client)
    assert sorted(s) == ["300364", "600519"] and s["300364"]["held_shares"] == 0 and s["600519"]["held_shares"] == 100
