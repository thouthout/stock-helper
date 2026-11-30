import pytest

pytestmark = pytest.mark.usefixtures("stocks")
S = {"code": "300364"}
DAY = {
    "code": "300364",
    "open_price": 24.5,
    "close_price": 24.4,
    "open_shares": 4000,
    "settings": {"budget_amt": 3960, "max_n": 3, "plan_lot_f": 1000, "plan_lot_r": 1000, "stop": 2},
    "review_note": "早盘冲高反T，尾盘买回",
    "trades": [
        {"kind": "ro", "price": 24.8, "shares": 1000},
        {"kind": "rc", "price": 24.5, "shares": 1000, "note": "尾盘"},
    ],
}


def test_health(client):
    assert client.get("/api/health").json() == {"ok": True}


def test_put_get_roundtrip_and_analysis(client):
    r = client.put("/api/days/2026-11-25", json=DAY)
    assert r.status_code == 200, r.text
    got = client.get("/api/days/2026-11-25", params=S).json()
    assert got["code"] == "300364" and got["name"] == "中文在线" and got["open_shares"] == 4000
    assert [t["seq"] for t in got["trades"]] == [1, 2]
    assert got["trades"][1]["note"] == "尾盘"
    assert got["analysis"]["pnl"] == 300.0       # 24.8 卖，24.5 买回，1000 股
    assert got["analysis"]["violations"] == []
    assert got["settings"]["stop"] == 2


def test_put_is_idempotent_and_replaces_trades(client):
    client.put("/api/days/2026-11-25", json=DAY)
    one = dict(DAY, trades=[DAY["trades"][0]])
    client.put("/api/days/2026-11-25", json=one)
    client.put("/api/days/2026-11-25", json=one)
    got = client.get("/api/days/2026-11-25", params=S).json()
    assert len(got["trades"]) == 1
    assert got["analysis"]["share_gap"] == -1000
    assert any(v["code"] == "close_shares" for v in got["analysis"]["violations"])


def test_list_stats_export_delete(client):
    client.put("/api/days/2026-11-24", json=dict(DAY, trades=[
        {"kind": "fo", "price": 10, "shares": 1000}, {"kind": "fc", "price": 10.5, "shares": 1000}]))
    client.put("/api/days/2026-11-25", json=DAY)

    lst = client.get("/api/days").json()["days"]
    assert [d["day"] for d in lst] == ["2026-11-25", "2026-11-24"]       # 新的在前
    assert lst[0]["has_note"] is True and "trades" not in lst[0]
    assert client.get("/api/days", params={"date_from": "2026-11-25"}).json()["days"][0]["day"] == "2026-11-25"
    assert len(client.get("/api/days", params={"date_from": "2026-11-25"}).json()["days"]) == 1

    s = client.get("/api/stats").json()
    assert s["n_legs"] == 2 and s["wins"] == 2 and s["total_pnl"] == 800.0   # +500 正T, +300 反T
    assert s["win_rate"] == 1.0

    csv_text = client.get("/api/export.csv").content.decode("utf-8-sig")
    lines = csv_text.strip().splitlines()
    assert lines[0] == "日期,股票代码,股票名称,序号,类型,成交价,股数,成交时间,备注"
    assert len(lines) == 5 and "反T 卖出" in csv_text

    assert client.delete("/api/days/2026-11-24", params=S).status_code == 204
    assert client.get("/api/days/2026-11-24", params=S).status_code == 404
    assert client.delete("/api/days/2026-11-24", params=S).status_code == 404
    assert client.get("/api/stats").json()["days"] == 1                    # 删日也带走了成交记录


def test_validation(client):
    bad = lambda **kw: client.put("/api/days/2026-11-25", json=dict(DAY, **kw))
    assert bad(trades=[{"kind": "xx", "price": 1, "shares": 100}]).status_code == 422
    assert bad(trades=[{"kind": "fo", "price": 0, "shares": 100}]).status_code == 422
    assert bad(trades=[{"kind": "fo", "price": 1, "shares": 0}]).status_code == 422
    assert bad(trades=[{"kind": "fo", "price": 1.23456, "shares": 100}]).status_code == 422   # 最多 3 位小数
    assert bad(open_shares=-1).status_code == 422
    assert client.put("/api/days/1999-01-01", json=DAY).status_code == 422
    assert client.put("/api/days/2999-01-01", json=DAY).status_code == 422
    assert client.put("/api/days/not-a-date", json=DAY).status_code == 422
    assert client.get("/api/days/2026-01-01", params=S).status_code == 404


def test_write_requires_json_content_type(client):
    r = client.put("/api/days/2026-11-25", content='{"x":1}', headers={"content-type": "text/plain"})
    assert r.status_code == 415
    assert client.get("/api/days/2026-11-25", params=S).status_code == 404           # 没写进去


def test_failed_put_does_not_wipe_existing_day(client):
    client.put("/api/days/2026-11-25", json=DAY)
    # 第二笔价格非法 → 整个请求 422，原有记录保持不变
    client.put("/api/days/2026-11-25", json=dict(DAY, trades=[{"kind": "fo", "price": -1, "shares": 100}]))
    assert len(client.get("/api/days/2026-11-25", params=S).json()["trades"]) == 2


def test_static_index_served_and_api_headers(client):
    r = client.get("/api/health")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"


def test_html_pages_are_no_store_and_scripts_revalidate(client):
    for path in ["/", "/stocks.html", "/journal.html"]:            # 页面：不许缓存（退出后点后退不能看到旧页面）
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "no-store", path
    for path in ["/nav.js", "/risk.js", "/refresh.js"]:             # 脚本：每次向服务器确认有没有更新
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "no-cache", path
    assert "复盘记录" in client.get("/nav.js").text and "股票管理" in client.get("/nav.js").text
    assert client.get("/nav.js").headers["content-type"].startswith(("text/javascript", "application/javascript"))
    assert client.get("/api/me").headers["cache-control"] == "no-store"
