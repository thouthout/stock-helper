import pytest

from app import accounts, users


def test_hash_and_verify():
    h = accounts.hash_password("correct horse")
    assert h.startswith("scrypt$") and "correct horse" not in h
    assert accounts.verify_password("correct horse", h)
    assert not accounts.verify_password("correct horsf", h)
    assert not accounts.verify_password("", h)
    assert accounts.hash_password("correct horse") != h            # 每次盐不同


@pytest.mark.parametrize("bad", ["", "plain-text", "scrypt$x$y", "bcrypt$1$2$3$aa$bb", "scrypt$16384$8$1$zz$zz"])
def test_verify_rejects_malformed_stored_hash(bad):
    assert accounts.verify_password("whatever", bad) is False


def test_valid_names():
    for ok in ["a", "alice", "bob_2", "zhang.san", "li-si", "t0", "a" * 32]:
        assert accounts.valid_name(ok), ok
    for bad in ["", "Alice", "_x", "-x", ".x", "a b", "a:b", "中文", "a" * 33, "a/b"]:
        assert not accounts.valid_name(bad), bad


def test_parse_users_ignores_comments_bad_lines_and_duplicates(caplog):
    h1, h2 = accounts.hash_password("password-one"), accounts.hash_password("password-two")
    text = f"# 注释\n\nalice:{h1}\nbad line without colon\nBob:{h2}\nnopass:\nbob:{h2}\ncarol:notscrypt\nalice:{h2}\n"
    got = accounts.parse_users(text)
    # 大写 Bob、没密码的 nopass、不是 scrypt 的 carol、重复的 alice 都被忽略；alice 取第一条
    assert got == {"alice": h1, "bob": h2}


def test_reserved_names_and_contact_formats():
    assert {"t0", "admin", "root"} <= accounts.RESERVED
    for ok in ["a@b.cn", "zhang.san+x@mail.example.com"]:
        assert accounts.EMAIL_RE.match(ok), ok
    for bad in ["a@b", "@b.cn", "a b@c.cn", "a@b..cn", "a@.cn"]:
        assert not accounts.EMAIL_RE.match(bad), bad
    for ok in ["13800138000", "+86 138-0013-8000", "021-12345678"]:
        assert accounts.PHONE_RE.match(ok), ok
    for bad in ["123", "abc12345678", "1" * 25, "138;0013"]:
        assert not accounts.PHONE_RE.match(bad), bad


# ---------------------------------------------------------------- 管理命令（后路；平时在网页的用户管理里操作）
def run(monkeypatch, *argv, passwords=()):
    it = iter(passwords)
    monkeypatch.setattr(users.getpass, "getpass", lambda prompt="": next(it))
    users.main(list(argv))


def rows(client):
    import app.db as db

    with db.pool.connection() as conn:
        return {r["user_name"]: r for r in conn.execute("select * from account").fetchall()}


def test_cli_add_passwd_approve_disable_role_remove_list(client, monkeypatch, capsys):
    run(monkeypatch, "add", "Carol", passwords=["password-one", "password-one"])              # 大小写会被规范成 carol
    run(monkeypatch, "add", "boss", "--admin", passwords=["password-two", "password-two"])
    got = rows(client)
    assert got["carol"]["status"] == "active" and got["carol"]["role"] == "user" and got["boss"]["role"] == "admin"
    assert accounts.verify_password("password-one", got["carol"]["password_hash"])
    assert client.get("/api/me", auth=("carol", "password-one")).status_code == 200            # 命令行建的账号直接能登录

    run(monkeypatch, "passwd", "carol", passwords=["password-new1", "password-new1"])
    assert client.get("/api/me", auth=("carol", "password-one")).status_code == 401
    assert client.get("/api/me", auth=("carol", "password-new1")).status_code == 200

    run(monkeypatch, "disable", "carol")
    assert rows(client)["carol"]["status"] == "disabled" and client.get("/api/me", auth=("carol", "password-new1")).status_code == 401
    run(monkeypatch, "approve", "carol")
    assert client.get("/api/me", auth=("carol", "password-new1")).status_code == 200
    run(monkeypatch, "admin", "carol")
    assert rows(client)["carol"]["role"] == "admin"
    run(monkeypatch, "user", "carol")
    assert rows(client)["carol"]["role"] == "user"

    capsys.readouterr()
    run(monkeypatch, "list")
    out = capsys.readouterr().out
    assert "carol\t正常\t普通用户" in out and "boss\t正常\t管理员" in out

    run(monkeypatch, "remove", "carol")
    assert "carol" not in rows(client)


def test_cli_rejects_bad_input(client, monkeypatch):
    before = set(rows(client))
    with pytest.raises(SystemExit):
        run(monkeypatch, "add", "alice", passwords=["password-one", "password-one"])          # 重复
    with pytest.raises(SystemExit):
        run(monkeypatch, "add", "bad name", passwords=["password-one", "password-one"])       # 非法用户名
    with pytest.raises(SystemExit):
        run(monkeypatch, "add", "carol", passwords=["short", "short"])                        # 太短
    with pytest.raises(SystemExit):
        run(monkeypatch, "add", "carol", passwords=["password-one", "different-pw1"])         # 两次不一致
    for cmd in ("remove", "approve", "disable", "admin"):
        with pytest.raises(SystemExit):
            run(monkeypatch, cmd, "nobody")
    with pytest.raises(SystemExit):
        run(monkeypatch, "passwd", "nobody", passwords=["password-one", "password-one"])
    assert set(rows(client)) == before                                                        # 失败的命令没改账号表


def test_cli_reads_database_url_from_the_env_file_when_not_set(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# 注释\nT0_USERS_FILE=/x\nDATABASE_URL=postgresql://u:p%40ss$1@127.0.0.1:5/db?options=-csearch_path%3Dstock\n", encoding="utf-8")
    assert users._url_from_env_file(str(f)) == "postgresql://u:p%40ss$1@127.0.0.1:5/db?options=-csearch_path%3Dstock"   # 原样取出，不经过 shell
    assert users._url_from_env_file(str(tmp_path / "missing")) is None
