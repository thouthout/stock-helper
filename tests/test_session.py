"""浏览器登录：登录页 + 会话 Cookie。重点是"退出登录"真的作废会话，以及浏览器不能再靠 Basic 缓存绕过去。"""
import hashlib

import pytest

from conftest import ALICE, BOB, write_whitelist

NOAUTH = lambda r: r      # 让请求不带 client 默认的 Basic 头
HTML = {"accept": "text/html,application/xhtml+xml"}
BROWSER = {"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors"}     # 浏览器发的请求一定带这些头，网页脚本伪造不了


def basic(user, pw):
    import base64

    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


def login(client, who=ALICE, **kw):
    return client.post("/api/login", json={"username": who[0], "password": who[1]}, auth=NOAUTH, **kw)


def token_of(r):
    return r.cookies.get("t0session") or r.headers["set-cookie"].split("t0session=")[1].split(";")[0]


def me(client, token=None, **kw):
    if token is not None:
        client.cookies.clear()
        client.cookies.set("t0session", token)
    return client.get("/api/me", auth=NOAUTH, **kw)


# ---------------------------------------------------------------- 登录
def test_login_sets_an_httponly_session_cookie_and_cookie_alone_is_enough(client):
    r = login(client)
    assert r.status_code == 200 and r.json() == {"user": "alice", "role": "user"}
    sc = r.headers["set-cookie"].lower()
    assert "t0session=" in sc and "httponly" in sc and "samesite=lax" in sc and "path=/" in sc and "secure" not in sc    # http 下不带 Secure
    assert "max-age=2592000" in sc                                                                                      # 30 天
    assert me(client).json() == {"user": "alice", "role": "user", "nickname": "", "avatar": None}                      # 没有 Basic 头，只靠 Cookie


def test_server_stores_only_the_hash_of_the_token(client):
    import app.db as db

    t = token_of(login(client))
    with db.pool.connection() as conn:
        rows = conn.execute("select token_hash, user_name, expires_at > now() as live from login_session").fetchall()
    assert len(rows) == 1 and rows[0]["user_name"] == "alice" and rows[0]["live"]
    assert rows[0]["token_hash"] == hashlib.sha256(t.encode()).hexdigest() and t not in rows[0]["token_hash"]


def test_wrong_password_unknown_user_and_blank_fields_do_not_log_in(client):
    for body in [{"username": "alice", "password": "nope-nope-1"}, {"username": "mallory", "password": "whatever-12"},
                 {"username": "alice", "password": ""}, {"username": "", "password": ALICE[1]}]:
        r = client.post("/api/login", json=body, auth=NOAUTH)
        assert r.status_code == 401 and "set-cookie" not in r.headers, body
        assert r.json()["detail"] == "账号或密码不对"
    assert me(client).status_code == 401


def test_username_is_case_insensitive_and_trimmed(client):
    assert client.post("/api/login", json={"username": "  ALICE ", "password": ALICE[1]}, auth=NOAUTH).json() == {"user": "alice", "role": "user"}


def test_login_requires_json(client):
    r = client.post("/api/login", content="username=alice&password=x", headers={"content-type": "application/x-www-form-urlencoded"}, auth=NOAUTH)
    assert r.status_code == 415                                         # 跨站表单提交过不了


def test_every_login_gets_a_different_token(client):
    assert token_of(login(client)) != token_of(login(client))


# ---------------------------------------------------------------- 退出登录
def test_logout_really_revokes_the_session_on_the_server(client):
    t = token_of(login(client))
    assert me(client, t).status_code == 200
    r = client.post("/api/logout", json={}, auth=NOAUTH)
    assert r.status_code == 200 and "max-age=0" in r.headers["set-cookie"].lower()      # 浏览器那边的 Cookie 被清掉
    assert me(client, t).status_code == 401           # 关键：就算有人手里还留着旧令牌，服务器也不认了


def test_logout_only_ends_that_session(client):
    t1, t2 = token_of(login(client)), token_of(login(client, BOB))
    client.cookies.set("t0session", t1)
    client.post("/api/logout", json={}, auth=NOAUTH)
    assert me(client, t1).status_code == 401
    assert me(client, t2).json() == {"user": "bob", "role": "user", "nickname": "", "avatar": None}                     # 别的人、别的设备不受影响


def test_logout_is_idempotent_and_works_without_a_session(client):
    for _ in range(2):
        assert client.post("/api/logout", json={}, auth=NOAUTH).status_code == 200
    client.cookies.set("t0session", "not-a-real-token")
    assert client.post("/api/logout", json={}, auth=NOAUTH).status_code == 200


def test_after_logout_the_browser_must_log_in_again_even_with_cached_basic(client):
    """浏览器会把 Basic 密码缓存到关浏览器；退出后它仍会带上 Authorization。浏览器请求（带 Sec-Fetch-*）必须无视这个头。"""
    t = token_of(login(client))
    client.post("/api/logout", json={}, auth=NOAUTH)
    r = client.get("/api/me", auth=NOAUTH, headers={**basic(*ALICE), **BROWSER})
    assert r.status_code == 401
    assert client.get("/api/me", auth=NOAUTH, headers={**basic(*ALICE), "sec-fetch-mode": "navigate"}).status_code == 401
    assert client.get("/api/me", auth=NOAUTH, headers=basic(*ALICE)).status_code == 200      # 脚本/curl（没有 Sec-Fetch 头）仍可以用 Basic


# ---------------------------------------------------------------- 会话什么时候失效
def test_changing_a_password_or_removing_the_account_kills_its_sessions(client):
    t = token_of(login(client, BOB))
    assert me(client, t).status_code == 200
    write_whitelist({ALICE[0]: ALICE[1], BOB[0]: "a-brand-new-password"})
    assert me(client, t).status_code == 401                             # 改了密码，旧会话作废
    t = token_of(login(client, (BOB[0], "a-brand-new-password")))
    write_whitelist({ALICE[0]: ALICE[1]})
    assert me(client, t).status_code == 401                             # 账号被移出白名单，会话作废


def test_expired_sessions_are_rejected_and_cleaned_up_on_next_login(client):
    import app.db as db

    t = token_of(login(client))
    with db.pool.connection() as conn:
        conn.execute("update login_session set expires_at = now() - interval '1 second'")
    assert me(client, t).status_code == 401
    login(client)
    with db.pool.connection() as conn:
        assert conn.execute("select count(*) as n from login_session where expires_at < now()").fetchone()["n"] == 0


def test_a_session_works_on_every_api_and_gives_the_right_data(client):
    login(client)
    assert client.post("/api/stocks", json={"code": "300364", "name": "中文在线"}, auth=NOAUTH).status_code == 201
    assert [s["code"] for s in client.get("/api/stocks", auth=NOAUTH).json()["stocks"]] == ["300364"]
    client.cookies.clear()
    login(client, BOB)
    assert client.get("/api/stocks", auth=NOAUTH).json()["stocks"] == []         # bob 的会话看不到 alice 的数据


# ---------------------------------------------------------------- 没登录时
def test_unauthenticated_page_navigation_redirects_to_the_login_page(client):
    r = client.get("/", auth=NOAUTH, headers=HTML, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "login.html"
    r = client.get("/journal.html?code=300364", auth=NOAUTH, headers=HTML, follow_redirects=False)
    assert r.headers["location"] == "login.html?next=journal.html%3Fcode%3D300364"         # 登录后回到原来的页面
    assert client.get("/stocks.html", auth=NOAUTH, headers=HTML, follow_redirects=False).headers["location"] == "login.html?next=stocks.html"
    assert "no-store" in r.headers["cache-control"]


def test_unauthenticated_api_calls_get_401_json_never_a_redirect_or_a_basic_challenge(client):
    for path in ["/api/me", "/api/stocks", "/api/days", "/api/quote?code=300364"]:
        r = client.get(path, auth=NOAUTH, headers=HTML, follow_redirects=False)           # 就算它说想要 html
        assert r.status_code == 401 and r.json()["detail"] == "需要登录" and "www-authenticate" not in r.headers and "location" not in r.headers, path
    assert client.get("/", auth=NOAUTH, follow_redirects=False).status_code == 401           # 不要 html 的脚本请求：401
    assert client.put("/api/days/2026-11-25", auth=NOAUTH, content="{}", headers={"content-type": "text/plain"}).status_code == 401


def test_login_page_and_health_are_public_everything_else_is_not(client):
    r = client.get("/login.html", auth=NOAUTH)
    assert r.status_code == 200 and 'id="f"' in r.text and "api/login" in r.text
    assert client.get("/loginnext.js", auth=NOAUTH).status_code == 200
    assert client.get("/nav.js", auth=NOAUTH).status_code == 200            # 退出后点"后退"回到旧页面时，nav.js 必须能加载，它负责把人送去登录页
    assert client.get("/api/health", auth=NOAUTH).status_code == 200
    for path in ["/risk.js", "/refresh.js", "/stocks.html", "/index.html"]:
        assert client.get(path, auth=NOAUTH).status_code == 401, path


def test_pages_and_api_are_never_cached_so_back_button_after_logout_cannot_show_stale_content(client):
    login(client)
    for path in ["/", "/stocks.html", "/journal.html", "/login.html", "/api/me"]:
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store", (path, r.headers.get("cache-control"))
    assert client.get("/nav.js").headers["cache-control"] == "no-cache"     # 脚本仍可缓存但每次要确认
    assert client.post("/api/logout", json={}).status_code == 200
    r = client.get("/stocks.html", auth=NOAUTH, headers=HTML, follow_redirects=False)       # 退出后再请求页面：302 去登录页，而且这个跳转本身也不许缓存
    assert r.status_code == 302 and r.headers["location"].startswith("login.html") and r.headers["cache-control"] == "no-store"


def test_a_logged_in_browser_gets_the_pages(client):
    login(client)
    r = client.get("/", auth=NOAUTH, headers={**HTML, **BROWSER}, follow_redirects=False)
    assert r.status_code == 200 and "做T助手" in r.text
    assert client.get("/api/me", auth=NOAUTH, headers=BROWSER).json() == {"user": "alice", "role": "user", "nickname": "", "avatar": None}


# ---------------------------------------------------------------- 防暴力破解
def test_login_attempts_are_rate_limited_per_ip_but_existing_sessions_keep_working(client):
    from app import main

    t = token_of(login(client))
    for _ in range(main.FAIL_LIMIT):
        assert client.post("/api/login", json={"username": "alice", "password": "guess-guess-1"}, auth=NOAUTH).status_code == 401
    r = login(client)                                                    # 密码对了，但这个 IP 已被锁
    assert r.status_code == 429 and r.headers["retry-after"]
    assert me(client, t).status_code == 200                              # 已经登录的会话不受影响（别让攻击者把你锁在外面）
    client.cookies.clear()                                               # 没有会话了，只剩 Basic
    assert client.get("/api/me", headers=basic(*ALICE), auth=NOAUTH).status_code == 429   # 脚本用 Basic 也被挡


def test_failed_basic_attempts_count_towards_the_same_limit(client):
    from app import main

    for _ in range(main.FAIL_LIMIT):
        client.get("/api/me", auth=NOAUTH, headers=basic("alice", "wrong-password-1"))
    assert login(client).status_code == 429


# ---------------------------------------------------------------- Cookie 的 Path 和 Secure
def test_cookie_path_follows_the_prefix_nginx_forwards(client):
    r = login(client, headers={"x-forwarded-prefix": "/stock/t0"})
    assert "path=/stock/t0/" in r.headers["set-cookie"].lower()
    r = client.post("/api/logout", json={}, auth=NOAUTH, headers={"x-forwarded-prefix": "/stock/t0"})
    assert "path=/stock/t0/" in r.headers["set-cookie"].lower()          # 清 Cookie 必须用同一个 Path，否则清不掉


@pytest.mark.parametrize("bad", ["//evil.com", "/a b", "../x", "/stock/t0/../x", "http://evil", "/a;b", "/a?b=1", "/a b/c"])
def test_a_malformed_forwarded_prefix_is_ignored(client, bad):
    assert "path=/;" in login(client, headers={"x-forwarded-prefix": bad}).headers["set-cookie"].lower() + ";"


def test_cookie_is_marked_secure_over_https(client):
    r = client.post("https://testserver/api/login", json={"username": "alice", "password": ALICE[1]}, auth=NOAUTH)
    assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()
