"""截图识别持仓：解析模型的回复、按名称补代码、接口的权限 / 校验 / 限次 / 出错处理。模型和搜索全部打桩，不访问网络。"""
import base64
import json
import urllib.error

import pytest

from app import vision
from app.vision import VisionError
from conftest import ADMIN
from test_auth import anon

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def reply(items):
    return json.dumps({"choices": [{"message": {"content": json.dumps({"items": items}, ensure_ascii=False)}}]})


@pytest.fixture(autouse=True)
def vision_env(monkeypatch):          # 不能叫 clean：会盖掉 conftest 里同名的复位逻辑
    from app import main

    main._recog_hits.clear()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    monkeypatch.delenv("T0_VISION_MODEL", raising=False)
    yield
    main._recog_hits.clear()


# ---------------------------------------------------------------- 解析模型回复
def test_reply_wrapped_in_a_code_fence_or_chatter_is_still_parsed():
    text = '好的，结果如下：\n```json\n{"items":[{"name":"中文在线","code":"300364","shares":"1,000","cost_price":"22.380"}]}\n```'
    assert vision.parse_reply(text) == [{"name": "中文在线", "code": "300364", "shares": "1000", "cost_price": "22.380"}]


def test_every_field_is_taken_as_plain_text_and_bad_shapes_are_dropped():
    rows = vision.parse_reply(json.dumps({"items": [
        {"name": "平安银行", "code": "sz000001", "shares": 500, "cost_price": 11.2},          # 数字也收；代码里的字母去掉
        {"name": "某某股份", "code": "12345", "shares": "100", "cost_price": "1"},           # 代码不是 6 位：留空，等按名称去搜
        {"name": {"x": 1}, "code": None, "shares": True, "cost_price": ["1"]},               # 全是乱七八糟的类型：没有名称也没有代码，整行不要
        "不是对象",
        {"name": "带\n换行\x00的名称" + "长" * 50, "code": "", "shares": "", "cost_price": ""},
    ]}))
    assert rows[0] == {"name": "平安银行", "code": "000001", "shares": "500", "cost_price": "11.2"}
    assert rows[1]["code"] == "" and rows[1]["name"] == "某某股份"
    assert len(rows) == 3 and "\n" not in rows[2]["name"] and len(rows[2]["name"]) == 30


def test_too_many_rows_are_cut_and_no_holdings_is_an_empty_list():
    many = json.dumps({"items": [{"name": f"股{i}", "code": "", "shares": "1", "cost_price": "1"} for i in range(200)]})
    assert len(vision.parse_reply(many)) == vision.MAX_ROWS
    assert vision.parse_reply('{"items":[]}') == []


@pytest.mark.parametrize("text", ["", "图里没有持仓", "{不是 json}", '{"items": "x"}', '["a"]'])
def test_unusable_reply_is_an_error_not_an_empty_success(text):
    with pytest.raises(VisionError):
        vision.parse_reply(text)


# ---------------------------------------------------------------- 按名称补代码
def test_code_is_filled_only_when_exactly_one_stock_has_that_exact_name():
    def search(q):
        return {"中文在线": [{"code": "300364", "name": "中文在线"}, {"code": "159999", "name": "中文在线ETF"}],
                "平安": [{"code": "000001", "name": "平安银行"}, {"code": "601318", "name": "中国平安"}]}.get(q, [])

    rows = vision.resolve([{"name": "中文在线", "code": "", "shares": "1", "cost_price": "1"},
                           {"name": "平安", "code": "", "shares": "1", "cost_price": "1"},
                           {"name": "查不到", "code": "", "shares": "1", "cost_price": "1"},
                           {"name": "已有代码", "code": "600000", "shares": "1", "cost_price": "1"}], search)
    assert rows[0]["code"] == "300364" and rows[0]["candidates"] == []
    assert rows[1]["code"] == "" and [c["code"] for c in rows[1]["candidates"]] == ["000001", "601318"]      # 对不上唯一的：给候选，让人选
    assert rows[2]["code"] == "" and rows[2]["candidates"] == []
    assert rows[3]["code"] == "600000"                                                                        # 图里抄到了代码：不去搜


def test_search_failure_just_leaves_the_code_empty():
    def boom(q):
        raise RuntimeError("down")

    assert vision.resolve([{"name": "中文在线", "code": "", "shares": "1", "cost_price": "1"}], boom)[0]["code"] == ""


# ---------------------------------------------------------------- 调用模型
def test_request_carries_the_image_and_key_and_uses_the_configured_model(monkeypatch):
    seen = {}

    def fake(url, headers, body):
        seen.update(url=url, headers=headers, body=json.loads(body))
        return reply([{"name": "中文在线", "code": "300364", "shares": "1000", "cost_price": "22.38"}])

    monkeypatch.setattr(vision, "_post", fake)
    monkeypatch.setenv("T0_VISION_MODEL", "qwen-test")
    assert vision.recognize(URL)[0]["code"] == "300364"
    assert seen["url"].startswith("https://dashscope.aliyuncs.com/") and seen["headers"]["Authorization"] == "Bearer test-key"
    assert seen["body"]["model"] == "qwen-test" and seen["body"]["messages"][0]["content"][0]["image_url"]["url"] == URL


def test_missing_key_and_upstream_errors_become_clear_messages(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    with pytest.raises(VisionError) as e:
        vision.recognize(URL)
    assert e.value.status == 503 and "DASHSCOPE_API_KEY" in str(e.value)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "k")

    def http(code):
        def f(url, headers, body):
            raise urllib.error.HTTPError(url, code, "x", {}, None)
        return f

    for code, word in ((401, "Key"), (429, "稍后"), (500, "HTTP 500")):
        monkeypatch.setattr(vision, "_post", http(code))
        with pytest.raises(VisionError) as e:
            vision.recognize(URL)
        assert word in str(e.value) and "test-key" not in str(e.value)
    monkeypatch.setattr(vision, "_post", lambda *a: "not json")
    with pytest.raises(VisionError):
        vision.recognize(URL)


# ---------------------------------------------------------------- 接口
@pytest.mark.usefixtures("with_admin")
def test_endpoint_is_admin_only_and_returns_rows_without_saving(client, monkeypatch):
    from app import main

    monkeypatch.setattr(vision, "_post", lambda *a: reply([{"name": "中文在线", "code": "", "shares": "1000", "cost_price": "22.38"}]))
    monkeypatch.setattr(main.stock_search, "search", lambda q: [{"code": "300364", "name": "中文在线"}])
    assert anon(client, "POST", "/api/holdings/recognize", json={"data": URL}).status_code == 401
    assert client.post("/api/holdings/recognize", json={"data": URL}).status_code == 403                     # alice 是普通用户
    r = client.post("/api/holdings/recognize", json={"data": URL}, auth=ADMIN)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["items"] == [{"name": "中文在线", "code": "300364", "shares": "1000", "cost_price": "22.38", "candidates": []}]
    assert client.get("/api/holdings", auth=ADMIN).json()["holdings"] == []                                   # 识别不写库


@pytest.mark.usefixtures("with_admin")
def test_endpoint_rejects_non_images_and_oversized_and_limits_calls(client, monkeypatch):
    from app import main

    calls = []
    monkeypatch.setattr(vision, "_post", lambda *a: calls.append(1) or reply([]))
    post = lambda data: client.post("/api/holdings/recognize", json={"data": data}, auth=ADMIN)
    assert post("data:image/png;base64," + base64.b64encode(b"<svg onload=alert(1)>").decode()).status_code == 422
    assert post("not a data url").status_code == 422
    big = "data:image/png;base64," + base64.b64encode(PNG + b"\x00" * main.RECOG_MAX).decode()
    assert post(big).status_code == 413
    assert calls == []                                                                                         # 以上都没有去调模型
    monkeypatch.setattr(main, "RECOG_LIMIT", 2)
    assert [post(URL).status_code for _ in range(3)] == [200, 200, 429]
    assert len(calls) == 2


@pytest.mark.usefixtures("with_admin")
def test_endpoint_passes_on_the_vision_error_status(client, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    r = client.post("/api/holdings/recognize", json={"data": URL}, auth=ADMIN)
    assert r.status_code == 503 and "DASHSCOPE_API_KEY" in r.json()["detail"]
