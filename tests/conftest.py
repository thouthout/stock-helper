import os
import tempfile
from pathlib import Path

import psycopg
import pytest

from app import accounts

CODE_A, NAME_A = "300364", "中文在线"
CODE_B, NAME_B = "000001", "示例科技"
ALICE = ("alice", "alice-password-1")
BOB = ("bob", "bob-password-22")

ADMIN = ("root1", "root1-password-9")           # 管理员；只有测用户管理的用例才用（见 with_admin）

# 必须在 import app.main 之前定好：旧白名单文件指到一个不存在的位置（不导入），默认管理员名用测试专用的
os.environ["T0_USERS_FILE"] = str(Path(tempfile.mkdtemp(prefix="t0users-")) / "users.conf")
os.environ["T0_ADMIN"] = ADMIN[0]
os.environ["T0_SWING_CACHE"] = ""                      # 也不把扫描结果写到磁盘
os.environ["T0_SWING_AUTO"] = "0"                       # 测试里不起"短线筛选"的后台自动扫描（它会真的去连行情源）

_hashes: dict[str, str] = {}


def hashed(pw: str) -> str:
    """同一个密码只算一次 scrypt（每次几十毫秒，每个用例都重算太慢）。"""
    if pw not in _hashes:
        _hashes[pw] = accounts.hash_password(pw)
    return _hashes[pw]


def write_whitelist(users: dict[str, str], admins: tuple[str, ...] = ()) -> None:
    """把账号表整个换成这些账号（都是可登录状态）。名字沿用以前"白名单"的叫法。登录缓存故意不清，要测它能随账号变化失效。"""
    import app.db as db

    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("delete from account")
            for n, p in users.items():
                conn.execute("insert into account(user_name, password_hash, status, role) values (%s, %s, 'active', %s)",
                             (n, hashed(p), "admin" if n in admins else "user"))


@pytest.fixture(scope="session")
def client():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("设置 TEST_DATABASE_URL（库名必须含 test）后才跑接口测试")
    dbname = psycopg.conninfo.conninfo_to_dict(url).get("dbname", "")
    assert "test" in dbname, "测试会清空 public schema，库名必须含 test，防止误清真实库"
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("drop schema public cascade")
        c.execute("create schema public")
    os.environ["DATABASE_URL"] = url
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        c.auth = ALICE                 # 默认以 alice 身份请求；要用 bob 就在请求里传 auth=BOB
        yield c


REAL_RESOLVE = None


@pytest.fixture(autouse=True)
def clean(request):
    global REAL_RESOLVE
    if REAL_RESOLVE is None:
        from app import main as _m
        REAL_RESOLVE = _m._resolve_stock
    if "client" in request.fixturenames:
        request.getfixturevalue("client")
        import app.db as db
        from app import main

        write_whitelist({ALICE[0]: ALICE[1], BOB[0]: BOB[1]})     # 有的测试会改白名单，每个用例都复位
        main._fails.clear()
        main._reg_hits.clear()
        main._api_hits.clear()
        main._quote_all.clear()
        # 添加股票要先到行情里查代码。测试默认不访问行情：直接采用请求里的名称；要测"查不到不让加"的用例自己换回 REAL_RESOLVE
        request.getfixturevalue("monkeypatch").setattr(main, "_resolve_stock", lambda code, name, user: name or code)
        main._cache.clear()               # 每个用例开始时才清缓存
        request.getfixturevalue("client").cookies.clear()             # 上一个用例登录留下的 Cookie
        with db.pool.connection() as conn:
            conn.execute("delete from login_session")
            conn.execute("delete from stock")           # 记录随外键级联删除
            conn.execute("delete from holding")
    yield


@pytest.fixture
def with_admin(client):
    """账号表里多一个管理员 ADMIN（alice、bob 仍是普通用户）。"""
    write_whitelist({ALICE[0]: ALICE[1], BOB[0]: BOB[1], ADMIN[0]: ADMIN[1]}, admins=(ADMIN[0],))


@pytest.fixture
def stocks(client):
    """给 alice 和 bob 各建好两只股票（记录必须挂在已有的股票上）。"""
    for who in (ALICE, BOB):
        for code, name in ((CODE_A, NAME_A), (CODE_B, NAME_B)):
            r = client.post("/api/stocks", json={"code": code, "name": name}, auth=who)
            assert r.status_code == 201, r.text
