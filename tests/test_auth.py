"""登录白名单 + 用户之间数据隔离。"""
import base64

import pytest

from conftest import ALICE, BOB, write_whitelist

pytestmark = pytest.mark.usefixtures("stocks")
S = {"code": "300364"}
DAY = {
    "code": "300364", "open_price": 24.5, "close_price": 24.4, "open_shares": 4000,
    "settings": {"budget_amt": 3960, "max_n": 3, "plan_lot_f": 1000, "plan_lot_r": 1000},
    "review_note": "",
    "trades": [{"kind": "ro", "price": 24.8, "shares": 1000}, {"kind": "rc", "price": 24.5, "shares": 1000}],
}


def anon(client, method, url, **kw):
    # httpx：auth=None 会退回到 client 的默认 auth，所以用一个会清掉 Authorization 的方式
    return client.request(method, url, auth=lambda r: r, **kw)


def basic(user, pw):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


# ---------------------------------------------------------------- 登录
def test_health_is_open_but_nothing_else(client):
    assert anon(client, "GET", "/api/health").status_code == 200
    for path in ["/api/days", "/api/stats", "/api/me", "/api/export.csv", "/api/days/2026-11-25", "/", "/journal.html"]:
        r = anon(client, "GET", path)
        assert r.status_code == 401, path
        assert "www-authenticate" not in r.headers          # 不带这个头，浏览器就不会弹它自带的账号密码框


def test_write_without_login_is_rejected_before_anything_else(client):
    r = anon(client, "PUT", "/api/days/2026-11-25", content="{}", headers={"content-type": "text/plain"})
    assert r.status_code == 401
    assert anon(client, "DELETE", "/api/days/2026-11-25").status_code == 401


def test_wrong_password_unknown_user_and_garbage_header(client):
    assert anon(client, "GET", "/api/me", headers=basic("alice", "nope-nope-1")).status_code == 401
    assert anon(client, "GET", "/api/me", headers=basic("mallory", "whatever-12")).status_code == 401
    assert anon(client, "GET", "/api/me", headers={"Authorization": "Basic !!!not-base64!!!"}).status_code == 401
    assert anon(client, "GET", "/api/me", headers={"Authorization": "Bearer abc"}).status_code == 401
    assert anon(client, "GET", "/api/me", headers=basic("alice", "")).status_code == 401


def test_me_and_username_is_case_insensitive(client):
    assert client.get("/api/me").json() == {"user": "alice", "role": "user", "nickname": "", "avatar": None}
    assert client.get("/api/me", auth=BOB).json() == {"user": "bob", "role": "user", "nickname": "", "avatar": None}
    assert anon(client, "GET", "/api/me", headers=basic("ALICE", ALICE[1])).json() == {"user": "alice", "role": "user", "nickname": "", "avatar": None}


def test_static_pages_need_login_too(client):
    assert client.get("/").status_code == 200
    assert client.get("/journal.html").status_code == 200


def test_only_whitelisted_accounts_can_log_in(client):
    # 把 bob 从白名单拿掉：即使密码是对的、而且刚才已经登录成功缓存过，也立刻不能用
    assert client.get("/api/me", auth=BOB).status_code == 200
    write_whitelist({ALICE[0]: ALICE[1]})
    assert client.get("/api/me", auth=BOB).status_code == 401
    assert client.get("/api/me", auth=ALICE).status_code == 200


def test_password_change_takes_effect_immediately(client):
    assert client.get("/api/me", auth=BOB).status_code == 200
    write_whitelist({ALICE[0]: ALICE[1], BOB[0]: "a-brand-new-password"})
    assert client.get("/api/me", auth=BOB).status_code == 401              # 旧密码（含缓存）立刻失效
    assert client.get("/api/me", auth=("bob", "a-brand-new-password")).status_code == 200


def test_empty_whitelist_locks_everyone_out(client):
    write_whitelist({})
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/health").status_code == 200


def test_brute_force_lockout_then_429_even_for_right_password(client):
    from app import main

    for _ in range(main.FAIL_LIMIT):
        assert anon(client, "GET", "/api/me", headers=basic("alice", "guess-guess-1")).status_code == 401
    r = client.get("/api/me")                                     # 正确密码，但这个 IP 已被锁
    assert r.status_code == 429 and r.headers["retry-after"]
    assert client.get("/api/health").status_code == 200          # 探活不受影响


def test_request_without_credentials_does_not_count_as_a_failure(client):
    from app import main

    for _ in range(main.FAIL_LIMIT + 3):                          # 浏览器第一次没带凭据的请求会得到 401，不应累计
        assert anon(client, "GET", "/api/me").status_code == 401
    assert client.get("/api/me").status_code == 200


# ---------------------------------------------------------------- 数据隔离
def test_bob_cannot_see_alices_data(client):
    assert client.put("/api/days/2026-11-25", json=DAY).status_code == 200

    assert client.get("/api/days/2026-11-25", params=S, auth=BOB).status_code == 404
    assert client.get("/api/days", auth=BOB).json()["days"] == []
    st = client.get("/api/stats", auth=BOB).json()
    assert st["days"] == 0 and st["n_legs"] == 0 and st["total_pnl"] == 0
    csv_text = client.get("/api/export.csv", auth=BOB).content.decode("utf-8-sig")
    assert len(csv_text.strip().splitlines()) == 1                # 只有表头
    assert "中文在线" not in csv_text

    assert client.get("/api/days/2026-11-25", params=S).status_code == 200  # alice 自己能看到


def test_bob_cannot_delete_or_overwrite_alices_day(client):
    client.put("/api/days/2026-11-25", json=DAY)
    assert client.delete("/api/days/2026-11-25", params=S, auth=BOB).status_code == 404
    assert len(client.get("/api/days/2026-11-25", params=S).json()["trades"]) == 2

    r = client.put("/api/days/2026-11-25", auth=BOB, json=dict(DAY, review_note="BOB的笔记", trades=[{"kind": "fo", "price": 1, "shares": 100}]))
    assert r.status_code == 200
    a = client.get("/api/days/2026-11-25", params=S).json()                  # alice 的没被动
    assert a["review_note"] == "" and len(a["trades"]) == 2
    b = client.get("/api/days/2026-11-25", params=S, auth=BOB).json()
    assert b["review_note"] == "BOB的笔记" and len(b["trades"]) == 1


def test_same_day_two_users_are_independent_in_list_stats_and_csv(client):
    client.put("/api/days/2026-11-25", json=DAY)                   # alice：反T +300
    client.put("/api/days/2026-11-25", auth=BOB, json=dict(DAY, trades=[
        {"kind": "fo", "price": 10, "shares": 1000}, {"kind": "fc", "price": 9, "shares": 1000}]))   # bob：正T -1000

    assert client.get("/api/stats").json()["total_pnl"] == 300.0
    assert client.get("/api/stats", auth=BOB).json()["total_pnl"] == -1000.0
    assert [d["n_trades"] for d in client.get("/api/days").json()["days"]] == [2]
    assert [d["n_trades"] for d in client.get("/api/days", auth=BOB).json()["days"]] == [2]

    a_csv = client.get("/api/export.csv").content.decode("utf-8-sig")
    b_csv = client.get("/api/export.csv", auth=BOB).content.decode("utf-8-sig")
    assert "反T 卖出" in a_csv and "正T 买入" not in a_csv
    assert "正T 买入" in b_csv and "反T 卖出" not in b_csv


def test_deleting_my_day_leaves_the_other_users_same_day(client):
    client.put("/api/days/2026-11-25", json=DAY)
    client.put("/api/days/2026-11-25", auth=BOB, json=DAY)
    assert client.delete("/api/days/2026-11-25", params=S).status_code == 204
    assert client.get("/api/days/2026-11-25", params=S).status_code == 404
    assert len(client.get("/api/days/2026-11-25", params=S, auth=BOB).json()["trades"]) == 2
