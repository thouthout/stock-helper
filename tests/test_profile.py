"""个人信息：昵称、邮箱、电话、头像都是本人自己改；别人看不到、改不了。"""
import base64

import pytest

from conftest import ADMIN, ALICE, BOB
from test_auth import anon

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64                      # 只要文件头对就行，服务器不解码图片
JPG = b"\xff\xd8\xff\xe0" + b"\x01" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x02" * 32


def data_url(raw, mime="image/png"):
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


def upload(client, raw, mime="image/png", **kw):
    return client.post("/api/profile/avatar", json={"data": data_url(raw, mime)}, **kw)


def test_profile_starts_empty_and_can_be_edited(client):
    p = client.get("/api/profile").json()
    assert (p["user"], p["role"], p["nickname"], p["email"], p["phone"], p["avatar"]) == ("alice", "user", "", "", "", None) and p["created_at"]
    r = client.put("/api/profile", json={"nickname": "  小艾  ", "email": "alice@example.com", "phone": "138 0013 8000"})
    assert r.status_code == 200 and (r.json()["nickname"], r.json()["email"], r.json()["phone"]) == ("小艾", "alice@example.com", "138 0013 8000")
    assert client.get("/api/me").json()["nickname"] == "小艾"                                  # 菜单左下角用这个
    assert client.put("/api/profile", json={"nickname": "", "email": "", "phone": ""}).json()["nickname"] == ""   # 都可以清空
    assert "password" not in str(p) and "scrypt" not in str(p)


@pytest.mark.parametrize("body", [
    {"nickname": "x" * 21}, {"nickname": "a\nb"}, {"email": "not-an-email"}, {"email": "a@" + "b" * 100 + ".cn"}, {"phone": "abc"},
])
def test_bad_profile_values_are_rejected_and_nothing_changes(client, body):
    client.put("/api/profile", json={"nickname": "原来的", "email": "a@b.cn", "phone": "13800138000"})
    assert client.put("/api/profile", json=body).status_code == 422
    p = client.get("/api/profile").json()
    assert (p["nickname"], p["email"], p["phone"]) == ("原来的", "a@b.cn", "13800138000")


def test_username_role_and_status_cannot_be_changed_through_the_profile(client):
    client.put("/api/profile", json={"nickname": "n", "user": "root1", "role": "admin", "status": "disabled", "user_name": "x"})
    p = client.get("/api/profile").json()
    assert (p["user"], p["role"]) == ("alice", "user") and client.get("/api/admin/users").status_code == 403


def test_each_user_only_sees_and_edits_their_own_profile(client):
    client.put("/api/profile", json={"nickname": "小艾", "email": "alice@example.com"})
    upload(client, PNG)
    b = client.get("/api/profile", auth=BOB).json()
    assert (b["user"], b["nickname"], b["email"], b["avatar"]) == ("bob", "", "", None)
    assert client.get("/api/avatar", auth=BOB).status_code == 404                              # 拿不到别人的头像
    assert client.get("/api/me", auth=BOB).json()["nickname"] == ""
    client.put("/api/profile", json={"nickname": "鲍勃"}, auth=BOB)
    assert client.get("/api/profile").json()["nickname"] == "小艾"
    for method, path in (("GET", "/api/profile"), ("PUT", "/api/profile"), ("POST", "/api/profile/avatar"), ("DELETE", "/api/profile/avatar"), ("GET", "/api/avatar")):
        assert anon(client, method, path, json={} if method in ("PUT", "POST") else None).status_code == 401, (method, path)


@pytest.mark.parametrize("raw,mime", [(PNG, "image/png"), (JPG, "image/jpeg"), (WEBP, "image/webp")])
def test_avatar_upload_serve_replace_and_remove(client, raw, mime):
    assert client.get("/api/avatar").status_code == 404
    r = upload(client, raw, "image/x-whatever")                                               # 类型按文件头认，不信客户端写的
    assert r.status_code == 200 and r.json()["avatar"]
    v1 = r.json()["avatar"]
    g = client.get("/api/avatar")
    assert g.status_code == 200 and g.content == raw and g.headers["content-type"] == mime
    assert g.headers["x-content-type-options"] == "nosniff" and g.headers["content-security-policy"] == "default-src 'none'"
    assert client.get("/api/me").json()["avatar"] == v1
    v2 = upload(client, JPG).json()["avatar"]
    assert v2 != v1 and client.get("/api/avatar").content == JPG                              # 换头像：版本号变了，旧图不会被缓存挡住
    assert client.delete("/api/profile/avatar").json()["avatar"] is None
    assert client.get("/api/avatar").status_code == 404 and client.get("/api/me").json()["avatar"] is None


@pytest.mark.parametrize("data", [
    data_url(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "image/svg+xml"),   # 能带脚本的格式
    data_url(b"GIF89a" + b"\x00" * 32, "image/gif"), data_url(b"<html><script>1</script></html>", "image/png"),
    data_url(b"", "image/png"), "not a data url", "data:text/html;base64,PGI+", data_url(PNG).replace("base64,", "base64,!!!"),
])
def test_only_real_png_jpeg_webp_are_accepted_as_avatar(client, data):
    assert client.post("/api/profile/avatar", json={"data": data}).status_code == 422
    assert client.get("/api/avatar").status_code == 404


def test_oversized_avatar_is_rejected(client):
    from app import main

    assert upload(client, PNG + b"\x00" * main.AVATAR_MAX).status_code in (413, 422)
    assert client.get("/api/avatar").status_code == 404


def test_admin_list_shows_nickname_and_updated_contact_but_never_the_image_or_hash(client, with_admin):
    client.put("/api/profile", json={"nickname": "小艾", "email": "new@example.com", "phone": "13900139000"})
    upload(client, PNG)
    got = client.get("/api/admin/users", auth=ADMIN).json()
    a = {u["user"]: u for u in got["users"]}["alice"]
    assert (a["nickname"], a["email"], a["phone"]) == ("小艾", "new@example.com", "13900139000")
    assert a["avatar"] == client.get("/api/me").json()["avatar"] and "scrypt" not in str(got)   # 列表里只有头像的版本号，没有图片内容
    assert {u["user"]: u for u in got["users"]}["bob"]["avatar"] is None


def test_admin_can_fetch_other_users_avatars_for_the_list_but_normal_users_cannot(client, with_admin):
    upload(client, PNG)
    r = client.get("/api/admin/users/alice/avatar", auth=ADMIN)
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["content-security-policy"] == "default-src 'none'"
    assert client.get("/api/admin/users/bob/avatar", auth=ADMIN).status_code == 404            # 没上传过
    assert client.get("/api/admin/users/nobody/avatar", auth=ADMIN).status_code == 404
    assert client.get("/api/admin/users/alice/avatar", auth=BOB).status_code == 403            # 普通用户拿不到别人的
    assert client.get("/api/admin/users/alice/avatar").status_code == 403                      # 自己的也得走 /api/avatar
    assert anon(client, "GET", "/api/admin/users/alice/avatar").status_code == 401
    assert "api/admin/users/" in client.get("/users.html", auth=ADMIN).text and "/avatar?v=" in client.get("/users.html", auth=ADMIN).text


def test_profile_page_needs_login_and_nav_points_to_it(client):
    r = client.get("/profile.html")
    assert r.status_code == 200 and "api/profile" in r.text and "上传头像" in r.text and 'href="password.html"' in r.text
    assert anon(client, "GET", "/profile.html").status_code == 401
    nav = client.get("/nav.js").text
    assert 'href="profile.html"' in nav and "api/avatar?v=" in nav
