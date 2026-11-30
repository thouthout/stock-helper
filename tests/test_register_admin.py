"""注册制：自己申请账号 → 管理员审批 → 才能登录；用户管理只有管理员能用；旧白名单文件的导入。"""
import pytest

from conftest import ADMIN, ALICE, BOB, CODE_A, write_whitelist
from test_auth import anon, basic
from test_session import BROWSER, HTML, NOAUTH, token_of
from test_session import me as _me
from test_session import login as _login

NEW = ("carol", "carol-password-3")


def apply(client, name=NEW[0], password=NEW[1], **extra):
    return anon(client, "POST", "/api/register", json={"username": name, "password": password, **extra})


def login(client, who=ALICE):
    """登录并拿到响应，但不把 Cookie 留在共享的测试客户端里（否则后面用别的账号发的请求会被当成这个人）。"""
    r = _login(client, who)
    client.cookies.clear()
    return r


def me(client, token):
    r = _me(client, token)
    client.cookies.clear()
    return r


def account(name):
    import app.db as db

    with db.pool.connection() as conn:
        return conn.execute("select * from account where user_name = %s", (name,)).fetchone()


def act(client, name, action, who=ADMIN):
    return client.post(f"/api/admin/users/{name}/action", json={"action": action}, auth=who)


def listed(client, who=ADMIN):
    return {u["user"]: u for u in client.get("/api/admin/users", auth=who).json()["users"]}


pytestmark = pytest.mark.usefixtures("with_admin")


# ---------------------------------------------------------------- 申请
def test_register_creates_a_pending_account_that_cannot_log_in_until_approved(client):
    r = apply(client, note="我是 wayne 的朋友", email="carol@example.com", phone="138 0013 8000")
    assert r.status_code == 201 and r.json() == {"user": "carol", "status": "pending"}
    row = account("carol")
    assert row["status"] == "pending" and row["role"] == "user" and row["email"] == "carol@example.com" and row["phone"] == "138 0013 8000"
    assert row["password_hash"].startswith("scrypt$") and NEW[1] not in row["password_hash"]

    r = login(client, NEW)
    assert r.status_code == 403 and "等管理员审批" in r.json()["detail"] and "set-cookie" not in r.headers
    assert client.get("/api/me", auth=NEW).status_code == 401                                 # 脚本用 Basic 也不行
    assert login(client, (NEW[0], "wrong-password-0")).status_code == 401                     # 密码不对：不透露账号状态

    assert act(client, "carol", "approve").status_code == 200
    assert login(client, NEW).json() == {"user": "carol", "role": "user"}
    assert client.get("/api/me", auth=NEW).json() == {"user": "carol", "role": "user", "nickname": "", "avatar": None}
    row = account("carol")
    assert row["status"] == "active" and row["decided_by"] == ADMIN[0] and row["decided_at"] is not None


def test_optional_fields_can_be_left_out_and_username_is_normalized(client):
    r = apply(client, name="  Carol ")
    assert r.status_code == 201 and r.json()["user"] == "carol"
    row = account("carol")
    assert (row["note"], row["email"], row["phone"]) == ("", "", "")


@pytest.mark.parametrize("body", [
    {"username": "", "password": "password-123"}, {"username": "中文名", "password": "password-123"},
    {"username": "a b", "password": "password-123"}, {"username": "x" * 33, "password": "password-123"},
    {"username": "carol", "password": "short"}, {"username": "carol", "password": ""},
    {"username": "carol", "password": "password-123", "email": "not-an-email"},
    {"username": "carol", "password": "password-123", "phone": "abc"},
    {"username": "carol", "password": "password-123", "note": "x" * 201},
    {"username": "carol", "password": "password-123", "note": "a\nb"},
    {"password": "password-123"}, {"username": "carol"}, {},
])
def test_invalid_applications_are_rejected_and_nothing_is_saved(client, body):
    assert anon(client, "POST", "/api/register", json=body).status_code == 422
    assert account("carol") is None


def test_taken_and_reserved_usernames(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "REG_LIMIT", 100)
    assert apply(client, name="alice").status_code == 409                                     # 已有账号
    assert apply(client, name="ALICE").status_code == 409                                     # 大小写不算新名字
    for name in ("t0", "admin", "root"):
        r = apply(client, name=name)
        assert r.status_code == 409 and account(name) is None, name
    assert apply(client).status_code == 201
    assert apply(client).status_code == 409                                                   # 待审批的名字也算被占用
    assert account("alice")["status"] == "active"                                             # 没有被覆盖


def test_register_is_public_json_only_and_never_logs_you_in(client):
    r = anon(client, "POST", "/api/register", content="username=carol&password=password-123",
             headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415
    r = apply(client)
    assert r.status_code == 201 and "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"


def test_applications_are_rate_limited_per_ip(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "REG_LIMIT", 2)
    assert apply(client, name="u1").status_code == 201
    assert apply(client, name="u2").status_code == 201
    r = apply(client, name="u3")
    assert r.status_code == 429 and r.headers["retry-after"] and account("u3") is None


def test_no_new_applications_while_too_many_are_waiting(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "PENDING_MAX", 2)
    assert apply(client, name="u1").status_code == 201
    assert apply(client, name="u2").status_code == 201
    r = apply(client, name="u3")
    assert r.status_code == 503 and "暂时不接受" in r.json()["detail"] and account("u3") is None
    act(client, "u1", "approve")                                                              # 处理掉一个就又能申请
    assert apply(client, name="u3").status_code == 201


# ---------------------------------------------------------------- 只有管理员能用用户管理
def test_admin_endpoints_are_for_admins_only(client):
    apply(client, email="carol@example.com")
    for who in (ALICE, BOB):
        assert client.get("/api/admin/users", auth=who).status_code == 403
        assert act(client, "carol", "approve", who=who).status_code == 403
        assert client.post("/api/admin/users/carol/password", json={"password": "new-password-1"}, auth=who).status_code == 403
        assert client.delete("/api/admin/users/carol", auth=who).status_code == 403
    assert anon(client, "GET", "/api/admin/users").status_code == 401
    assert anon(client, "POST", "/api/admin/users/carol/action", json={"action": "approve"}).status_code == 401
    assert account("carol")["status"] == "pending"                                            # 谁都没动到它
    assert "carol@example.com" not in client.get("/api/me").text                              # 普通接口不带别人的联系方式


def test_me_tells_the_role_and_only_admins_get_the_pending_count(client):
    assert client.get("/api/me").json() == {"user": "alice", "role": "user", "nickname": "", "avatar": None}
    assert client.get("/api/me", auth=ADMIN).json() == {"user": ADMIN[0], "role": "admin", "nickname": "", "avatar": None, "pending": 0}
    apply(client, name="u1"); apply(client, name="u2")
    assert client.get("/api/me", auth=ADMIN).json()["pending"] == 2
    act(client, "u1", "reject")
    assert client.get("/api/me", auth=ADMIN).json()["pending"] == 1


def test_users_page_is_served_to_admins_only(client):
    r = client.get("/users.html", auth=ADMIN)
    assert r.status_code == 200 and "用户管理" in r.text and "api/admin/users" in r.text and r.headers["cache-control"] == "no-store"
    r = client.get("/users.html", follow_redirects=False)                                     # 普通用户：送回首页
    assert r.status_code == 302 and r.headers["location"] == "./"
    r = client.get("/users.html", auth=NOAUTH, headers={**HTML, **BROWSER}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("login.html")            # 没登录：去登录页
    nav = client.get("/nav.js").text
    assert "users.html" in nav and "j.role !== 'admin'" in nav and "t0-badge" in nav


def test_admin_list_puts_pending_first_and_shows_what_the_applicant_filled_in(client, stocks):
    apply(client, note="朋友介绍", email="carol@example.com", phone="13800138000")
    login(client)                                                                             # alice 登录一次
    got = client.get("/api/admin/users", auth=ADMIN).json()
    assert got["me"] == ADMIN[0] and got["users"][0]["user"] == "carol"
    c = got["users"][0]
    assert (c["status"], c["role"], c["note"], c["email"], c["phone"]) == ("pending", "user", "朋友介绍", "carol@example.com", "13800138000")
    assert c["last_login"] is None and c["stocks"] == 0 and c["days"] == 0
    a = {u["user"]: u for u in got["users"]}["alice"]
    assert a["status"] == "active" and a["stocks"] == 2 and a["last_login"] is not None
    assert "password" not in str(got) and "scrypt" not in str(got)                            # 哈希绝不外传


# ---------------------------------------------------------------- 审批和管理动作
def test_reject_then_reconsider(client):
    apply(client)
    assert act(client, "carol", "reject").json()["status"] == "rejected"
    r = login(client, NEW)
    assert r.status_code == 403 and "没有通过" in r.json()["detail"]
    assert act(client, "carol", "approve").json()["status"] == "active"                       # 拒绝后还能改为通过
    assert login(client, NEW).status_code == 200


def test_disable_logs_the_user_out_everywhere_and_enable_restores_access(client, stocks):
    t = token_of(login(client, BOB))
    assert me(client, t).status_code == 200 and client.get("/api/me", auth=BOB).status_code == 200
    assert act(client, "bob", "disable").json()["status"] == "disabled"
    assert me(client, t).status_code == 401                                                   # 已登录的会话立刻失效
    assert client.get("/api/me", auth=BOB).status_code == 401                                 # Basic（含 5 分钟缓存）也立刻失效
    r = login(client, BOB)
    assert r.status_code == 403 and "已被停用" in r.json()["detail"]
    assert act(client, "bob", "enable").json()["status"] == "active"
    assert login(client, BOB).status_code == 200
    assert [s["code"] for s in client.get("/api/stocks", auth=BOB).json()["stocks"]]          # 数据还在


def test_roles_can_be_granted_and_revoked(client):
    assert act(client, "alice", "make_admin").json()["role"] == "admin"
    assert client.get("/api/admin/users").status_code == 200                                  # alice 现在能用用户管理
    assert act(client, ADMIN[0], "make_user", who=ALICE).json()["role"] == "user"             # 另一个管理员可以被降级
    assert client.get("/api/admin/users", auth=ADMIN).status_code == 403
    assert client.get("/users.html", auth=ADMIN, follow_redirects=False).status_code == 302


def test_an_admin_cannot_lock_themself_out(client):
    for action in ("disable", "make_user", "reject"):
        r = act(client, ADMIN[0], action)
        assert r.status_code == 409 and "自己" in r.json()["detail"], action
    row = account(ADMIN[0])
    assert row["status"] == "active" and row["role"] == "admin"
    assert client.delete(f"/api/admin/users/{ADMIN[0]}", auth=ADMIN).status_code == 409


def test_actions_that_do_not_fit_the_current_state_are_refused(client):
    apply(client)
    cases = [("carol", "disable"), ("carol", "enable"), ("carol", "make_admin"),              # 待审批的不能停用/恢复/设管理员
             ("alice", "approve"), ("alice", "reject"), ("alice", "enable"), ("alice", "make_user")]
    for name, action in cases:
        assert act(client, name, action).status_code == 409, (name, action)
    assert act(client, "nobody", "approve").status_code == 404
    assert client.post("/api/admin/users/alice/action", json={"action": "explode"}, auth=ADMIN).status_code == 422
    assert account("carol")["status"] == "pending" and account("alice")["status"] == "active"


def test_reset_password_kills_old_sessions_and_old_password(client):
    t = token_of(login(client, BOB))
    r = client.post("/api/admin/users/bob/password", json={"password": "short"}, auth=ADMIN)
    assert r.status_code == 422 and me(client, t).status_code == 200                          # 太短：没改
    assert client.post("/api/admin/users/bob/password", json={"password": "a-brand-new-password"}, auth=ADMIN).status_code == 200
    assert me(client, t).status_code == 401
    assert login(client, BOB).status_code == 401
    assert login(client, ("bob", "a-brand-new-password")).status_code == 200
    assert client.post("/api/admin/users/nobody/password", json={"password": "a-brand-new-password"}, auth=ADMIN).status_code == 404


def test_only_unused_applications_can_be_deleted(client, stocks):
    apply(client, email="carol@example.com")
    assert client.delete("/api/admin/users/alice", auth=ADMIN).status_code == 409             # 在用的账号只能停用
    act(client, "bob", "disable")
    assert client.delete("/api/admin/users/bob", auth=ADMIN).status_code == 409               # 停用的也不能删（有数据）
    assert client.delete("/api/admin/users/carol", auth=ADMIN).status_code == 204
    assert account("carol") is None and "carol" not in listed(client)                         # 联系方式跟着没了
    assert client.delete("/api/admin/users/carol", auth=ADMIN).status_code == 404
    assert apply(client).status_code == 201                                                   # 名字放出来了，可以重新申请
    act(client, "carol", "reject")
    assert client.delete("/api/admin/users/carol", auth=ADMIN).status_code == 204             # 已拒绝的也能删
    assert [s["code"] for s in client.get("/api/stocks").json()["stocks"]].count(CODE_A) == 1  # 别人的数据没受影响


def test_admin_cannot_read_other_peoples_trading_data(client, stocks):
    assert client.get("/api/stocks", auth=ADMIN).json()["stocks"] == []                       # 管理员只看得到自己的
    assert client.get("/api/days", auth=ADMIN).json()["days"] == []


# ---------------------------------------------------------------- 页面
def test_register_and_login_pages_are_public_and_carry_the_disclaimer(client):
    for path in ("/register.html", "/login.html"):
        r = anon(client, "GET", path)
        assert r.status_code == 200 and "不构成任何投资建议" in r.text and r.headers["cache-control"] == "no-store", path
    reg = anon(client, "GET", "/register.html").text
    assert "api/register" in reg and "选填" in reg and 'id="email"' in reg and 'id="phone"' in reg and 'id="note"' in reg
    assert 'href="register.html"' in anon(client, "GET", "/login.html").text


# ---------------------------------------------------------------- 旧白名单文件导入、管理员兜底
def test_old_whitelist_file_is_imported_once_with_the_default_admin(client, tmp_path, monkeypatch):
    from app import accounts, main

    h1, h2 = accounts.hash_password("password-one"), accounts.hash_password("password-two")
    f = tmp_path / "users.conf"
    f.write_text(f"# 旧文件\n{ADMIN[0]}:{h1}\nzhang:{h2}\n", encoding="utf-8")
    monkeypatch.setattr(main, "USERS_FILE", f)
    write_whitelist({})
    main._bootstrap_accounts()
    assert (account(ADMIN[0])["role"], account(ADMIN[0])["status"], account(ADMIN[0])["password_hash"]) == ("admin", "active", h1)
    assert (account("zhang")["role"], account("zhang")["status"]) == ("user", "active")
    assert client.get("/api/me", auth=("zhang", "password-two")).status_code == 200            # 密码原样可用
    assert client.get("/api/admin/users", auth=(ADMIN[0], "password-one")).status_code == 200

    f.write_text(f"{ADMIN[0]}:{h1}\nzhang:{h2}\nlate:{h2}\n", encoding="utf-8")                # 表里已经有账号：文件不再读
    main._bootstrap_accounts()
    assert account("late") is None


def test_startup_makes_sure_there_is_an_admin(client, tmp_path, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "USERS_FILE", tmp_path / "missing.conf")
    write_whitelist({ALICE[0]: ALICE[1], ADMIN[0]: ADMIN[1]})                                 # 默认管理员账号在，但不是管理员
    main._bootstrap_accounts()
    assert account(ADMIN[0])["role"] == "admin" and account("alice")["role"] == "user"
    write_whitelist({ALICE[0]: ALICE[1], BOB[0]: BOB[1]}, admins=("bob",))                    # 已经有别的管理员：不乱动
    main._bootstrap_accounts()
    assert account("bob")["role"] == "admin" and account("alice")["role"] == "user"
    write_whitelist({ALICE[0]: ALICE[1]})                                                     # 默认管理员不存在：不凭空造账号
    main._bootstrap_accounts()
    assert account(ADMIN[0]) is None and account("alice")["role"] == "user"


# ---------------------------------------------------------------- 全站行情总量
def test_quotes_have_a_site_wide_cap_across_accounts(client, monkeypatch):
    from app import main, quotes

    monkeypatch.setattr(quotes, "get_quote", lambda code: {"code": code, "price": 1.0})
    monkeypatch.setattr(main, "QUOTE_GLOBAL_LIMIT", 3)
    codes = [client.get("/api/quote", params={"code": "300364"}, auth=who).status_code for who in (ALICE, BOB, ALICE, BOB, ADMIN)]
    assert codes == [200, 200, 200, 429, 429]                                                 # 每个人都没到自己的上限，但全站到了


# ---------------------------------------------------------------- 自己改密码
NEWPW = "bob-brand-new-pw-7"


def change(client, old, new, **kw):
    return client.post("/api/password", json={"old_password": old, "new_password": new}, **kw)


def test_change_own_password_keeps_this_browser_and_logs_out_the_others(client):
    here, other = token_of(login(client, BOB)), token_of(login(client, BOB))
    client.cookies.set("t0session", here)
    r = change(client, BOB[1], NEWPW, auth=NOAUTH)
    client.cookies.clear()
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert me(client, here).status_code == 200                                               # 当前浏览器还登录着
    assert me(client, other).status_code == 401                                              # 别的设备被退出
    assert login(client, BOB).status_code == 401 and login(client, ("bob", NEWPW)).status_code == 200
    assert client.get("/api/me", auth=BOB).status_code == 401                                # 旧密码的 Basic 也不行了
    assert client.get("/api/me").status_code == 200                                          # 别人不受影响


def test_change_password_needs_the_right_old_password_and_a_decent_new_one(client):
    assert change(client, "wrong-old-pw-1", NEWPW, auth=BOB).status_code == 403
    assert change(client, BOB[1], "short", auth=BOB).status_code == 422
    assert change(client, BOB[1], BOB[1], auth=BOB).status_code == 422                       # 新旧一样
    assert client.post("/api/password", json={"new_password": NEWPW}, auth=BOB).status_code == 422
    assert anon(client, "POST", "/api/password", json={"old_password": BOB[1], "new_password": NEWPW}).status_code == 401
    assert client.get("/api/me", auth=BOB).status_code == 200                                # 都没改成
    assert change(client, BOB[1], NEWPW, auth=BOB).status_code == 200                        # 用 Basic 也能改
    assert client.get("/api/me", auth=("bob", NEWPW)).status_code == 200


def test_guessing_the_old_password_is_rate_limited(client):
    from app import main

    for _ in range(main.FAIL_LIMIT):
        assert change(client, "guess-guess-1", NEWPW, auth=BOB).status_code == 403
    assert change(client, BOB[1], NEWPW, auth=BOB).status_code == 429                        # 锁住之后，对的也先不放行
    main._fails.clear()
    assert client.get("/api/me", auth=BOB).status_code == 200                                # 密码没被改掉


def test_a_user_can_replace_the_password_the_admin_set_for_them(client):
    client.post("/api/admin/users/bob/password", json={"password": "set-by-admin-01"}, auth=ADMIN)
    assert change(client, "set-by-admin-01", NEWPW, auth=("bob", "set-by-admin-01")).status_code == 200
    assert login(client, ("bob", "set-by-admin-01")).status_code == 401 and login(client, ("bob", NEWPW)).status_code == 200


def test_password_page_needs_login_and_nav_links_to_it(client):
    r = client.get("/password.html")
    assert r.status_code == 200 and "api/password" in r.text and "修改密码" in r.text
    r = client.get("/password.html", auth=NOAUTH, headers={**HTML, **BROWSER}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "login.html?next=password.html"
    assert 'href="password.html"' in client.get("/profile.html").text                        # 入口在个人信息页里
