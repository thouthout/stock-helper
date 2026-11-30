"""页面由应用输出：脚本地址带内容哈希（可长期缓存）、当前账号信息直接写在页面里（省一次 /api/me）。"""
import json
import re

import pytest

from conftest import ADMIN, ALICE
from test_auth import anon
from test_profile import PNG, upload

LONG = "private, max-age=31536000, immutable"


def boot_of(html):
    m = re.search(r"<script>window\.T0_BOOT=(.*?)</script>", html)
    return json.loads(m.group(1)) if m else None


def test_pages_embed_who_is_logged_in_so_the_menu_needs_no_extra_request(client, with_admin):
    for path in ("/", "/index.html", "/chart.html", "/journal.html", "/stocks.html", "/profile.html", "/password.html"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and r.headers["content-type"].startswith("text/html"), path
        assert boot_of(r.text) == client.get("/api/me").json() == {"user": "alice", "role": "user", "nickname": "", "avatar": None}, path
    assert boot_of(client.get("/users.html", auth=ADMIN).text) == {"user": ADMIN[0], "role": "admin", "nickname": "", "avatar": None, "pending": 0}
    nav, idx = client.get("/nav.js").text, client.get("/").text
    assert "window.T0_BOOT" in nav and "window.T0_BOOT" in idx                                # 页面脚本确实会用它


def test_public_pages_carry_no_account_info(client):
    for path in ("/login.html", "/register.html"):
        r = anon(client, "GET", path)
        assert r.status_code == 200 and "T0_BOOT" not in r.text and r.headers["cache-control"] == "no-store", path


def test_a_nickname_cannot_break_out_of_the_inline_script(client):
    evil = "</script><img src=x>"                                                           # 20 个字符，正好在昵称长度上限内
    assert client.put("/api/profile", json={"nickname": evil}).status_code == 200
    html = client.get("/").text
    assert "</script><img" not in html and html.count("<img src=x>") == 0
    assert boot_of(html)["nickname"] == evil                                                  # 转义后内容不变


def test_script_urls_are_versioned_and_versioned_scripts_are_cached_for_long(client):
    html = client.get("/").text
    srcs = re.findall(r'<script src="([^"]+)"></script>', html)
    assert [s.split("?")[0] for s in srcs] == ["nav.js", "indicators.js", "risk.js", "refresh.js"]
    for src in srcs:
        assert re.fullmatch(r"[a-z]+\.js\?v=[0-9a-f]{12}", src), src
        r = client.get("/" + src)
        assert r.status_code == 200 and r.headers["cache-control"] == LONG, src
    assert client.get("/nav.js").headers["cache-control"] == "no-cache"                       # 不带版本号：照旧每次确认
    assert client.get("/nav.js?v=whatever").text == client.get("/nav.js").text
    assert re.search(r'<script src="loginnext\.js\?v=[0-9a-f]{12}">', anon(client, "GET", "/login.html").text)
    assert anon(client, "GET", "/risk.js?v=abc").status_code == 401                           # 带版本号也不能绕过登录


def test_version_changes_when_the_script_changes(client, tmp_path, monkeypatch):
    from app import main

    (tmp_path / "a.js").write_text("one", encoding="utf-8")
    monkeypatch.setattr(main, "STATIC", tmp_path)
    v1 = main._asset_version("a.js")
    assert v1 == main._asset_version("a.js") and len(v1) == 12
    (tmp_path / "a.js").write_text("two!", encoding="utf-8")
    assert main._asset_version("a.js") != v1
    assert main._asset_version("missing.js") == ""


def test_versioned_avatar_is_cacheable_but_unversioned_and_other_api_are_not(client, with_admin):
    v = upload(client, PNG).json()["avatar"]
    assert client.get("/api/avatar", params={"v": v}).headers["cache-control"] == LONG
    assert client.get(f"/api/admin/users/alice/avatar?v={v}", auth=ADMIN).headers["cache-control"] == LONG
    assert client.get("/api/avatar").headers["cache-control"] == "no-store"
    assert client.get("/api/me", params={"v": "1"}).headers["cache-control"] == "no-store"    # 别的接口加 v 也没用
    assert client.get("/api/stocks", params={"v": "1"}).headers["cache-control"] == "no-store"
    client.delete("/api/profile/avatar")
    r = client.get("/api/avatar", params={"v": v})
    assert r.status_code == 404 and r.headers["cache-control"] == "no-store"                  # 出错的响应不缓存


@pytest.mark.parametrize("path", ["/nope.html", "/../app/main.html", "/UPPER.html", "/a1.html"])
def test_unknown_pages_are_404(client, path):
    assert client.get(path).status_code == 404


def test_quote_is_cached_longer_once_the_market_has_closed(monkeypatch):
    from app import quotes

    quotes._cache.clear(); quotes._down_until.clear()
    calls, t = [], [1000.0]
    monkeypatch.setattr(quotes.time, "monotonic", lambda: t[0])
    state = {"closed": False}

    def fake(code, now):
        calls.append(code)
        return {"code": code, "price": 1.0, "closed": state["closed"]}

    monkeypatch.setattr(quotes, "fetch_tencent", fake)
    quotes.get_quote("300364"); t[0] += quotes.CACHE_TTL + 0.1; quotes.get_quote("300364")
    assert len(calls) == 2                                                                    # 盘中：过了 2 秒就重新取
    state["closed"] = True
    t[0] += quotes.CACHE_TTL + 0.1; quotes.get_quote("300364")
    t[0] += 30; quotes.get_quote("300364")
    assert len(calls) == 3                                                                    # 收盘后：30 秒内不再问上游
    t[0] += quotes.CLOSED_TTL; quotes.get_quote("300364")
    assert len(calls) == 4
    quotes._cache.clear()


# ---------------------------------------------------------------- 每个账号的接口总限速
def test_every_account_has_an_overall_api_rate_limit(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "API_LIMIT", 5)
    codes = [client.get(p).status_code for p in ("/api/me", "/api/stocks", "/api/days", "/api/profile", "/api/stats", "/api/me", "/api/stocks")]
    assert codes == [200, 200, 200, 200, 200, 429, 429]                                       # 不同接口合在一起算
    r = client.get("/api/me")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and "太频繁" in r.json()["detail"] and r.headers["cache-control"] == "no-store"
    assert client.put("/api/profile", json={"nickname": "x"}).status_code == 429              # 写接口也算
    from conftest import BOB
    assert client.get("/api/me", auth=BOB).status_code == 200                                 # 别的账号不受影响
    assert client.get("/").status_code == 200 and client.get("/nav.js").status_code == 200    # 页面和脚本不算在内
    assert anon(client, "GET", "/api/health").status_code == 200                              # 探活不受影响


def test_rejected_requests_do_not_extend_the_wait(client, monkeypatch):
    from app import main

    t = [5000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(main, "API_LIMIT", 2)
    assert [client.get("/api/me").status_code for _ in range(4)] == [200, 200, 429, 429]
    t[0] += main.API_WINDOW + 1
    assert client.get("/api/me").status_code == 200                                           # 过了一分钟就恢复，中间被拒的不计数


def test_unauthenticated_requests_are_not_counted_against_anyone(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "API_LIMIT", 2)
    for _ in range(5):
        assert anon(client, "GET", "/api/me").status_code == 401
    assert client.get("/api/me").status_code == 200 and main._api_hits.keys() == {"alice"}
