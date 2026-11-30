"""技能：读 SKILL.md、目录、提示词里怎么带、用户用「/」点名和助手自己读两条路、仓位计算器、接口。模型全部打桩。"""
import json

import pytest

from app import agent, agent_tools, positioning, skills
from conftest import ADMIN, ALICE
from test_agent import ASK, Model, events, said, wants

SKILL = """---
name: demo-skill
title: 演示技能
description: 用来测试的技能。用户问演示时用。
limits: 这里没有真数据
metadata:
  source: 嵌套的不要
---

# 演示

第一条规则：只说 A。
"""


@pytest.fixture(autouse=True)
def skills_env(monkeypatch, tmp_path):
    from app import main

    main._agent_hits.clear()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    monkeypatch.setenv("T0_SKILLS_DIR", str(tmp_path))
    d = tmp_path / "demo-skill"
    d.mkdir()
    (d / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (d / "evil.py").write_text("raise SystemExit('技能里的脚本不该被执行')", encoding="utf-8")
    skills._cache.clear()
    yield tmp_path
    skills._cache.clear()
    main._agent_hits.clear()


# ---------------------------------------------------------------- 读技能
def test_skill_file_is_parsed_and_listed_without_its_body(skills_env):
    assert skills.catalog() == [{"name": "demo-skill", "title": "演示技能", "description": "用来测试的技能。用户问演示时用。", "limits": "这里没有真数据"}]
    s = skills.get("demo-skill")
    assert s["body"].startswith("# 演示") and "第一条规则" in s["body"] and "嵌套的不要" not in json.dumps(skills.catalog(), ensure_ascii=False)


def test_bad_folders_names_and_files_are_skipped(skills_env):
    for name, text in (("no-front", "# 没有开头的说明"), ("wrong-name", SKILL), ("Bad_Name", SKILL.replace("demo-skill", "Bad_Name")),
                       ("no-desc", "---\nname: no-desc\n---\n正文"), ("empty-body", "---\nname: empty-body\ndescription: x\n---\n")):
        (skills_env / name).mkdir()
        (skills_env / name / "SKILL.md").write_text(text, encoding="utf-8")
    (skills_env / "just-a-file").write_text("x", encoding="utf-8")
    assert [s["name"] for s in skills.catalog()] == ["demo-skill"]
    for bad in ("../demo-skill", "demo-skill/../../etc", "", "DEMO-SKILL", None, "nope"):
        assert skills.get(bad) is None                                                  # 名字拼不出别的路径


def test_long_body_is_cut_and_edits_are_picked_up(skills_env):
    f = skills_env / "demo-skill" / "SKILL.md"
    f.write_text(SKILL + "长" * (skills.MAX_BODY + 500), encoding="utf-8")
    skills._cache.clear()
    assert len(skills.get("demo-skill")["body"]) < skills.MAX_BODY + 50 and "没有读入" in skills.get("demo-skill")["body"]
    assert skills.catalog() != [] and skills.all_skills()[0]["title"] == "演示技能"


def test_no_skills_directory_means_no_skills_and_no_tool(monkeypatch, tmp_path):
    monkeypatch.setenv("T0_SKILLS_DIR", str(tmp_path / "missing"))
    assert skills.catalog() == [] and "load_skill" not in agent_tools.build("alice")
    assert agent._skill_prompt([], None) == ""


# ---------------------------------------------------------------- 提示词和工具
def test_catalogue_goes_into_the_prompt_and_the_model_can_read_a_skill():
    tools = agent_tools.build("alice")
    assert "load_skill" in tools and tools["load_skill"].max_chars > skills.MAX_BODY
    r = tools["load_skill"].fn({"name": "demo-skill"})
    assert r["title"] == "演示技能" and "第一条规则" in r["instructions"] and r["limits_here"] == "这里没有真数据"
    with pytest.raises(ValueError):
        tools["load_skill"].fn({"name": "../x"})
    p = agent._skill_prompt(skills.catalog(), None)
    assert "demo-skill（演示技能）" in p and "load_skill" in p and "第一条规则" not in p            # 目录里只有说明，没有正文
    assert "不构成投资建议" in p and "先问用户" in p


def test_auto_loaded_skill_reaches_the_model_in_full(monkeypatch, skills_env):
    (skills_env / "demo-skill" / "SKILL.md").write_text(SKILL + "甲" * 9000, encoding="utf-8")       # 比普通工具结果的上限长
    skills._cache.clear()
    m, ev = Model(wants(("load_skill", {"name": "demo-skill"})), said("按演示技能：A")), []
    monkeypatch.setattr(agent, "_post", m)
    assert agent.run(ASK, agent_tools.build("alice"), ev.append, catalog=skills.catalog()) == "按演示技能：A"
    assert "demo-skill" in m.seen[0]["messages"][0]["content"]
    back = m.seen[1]["messages"][-1]["content"]
    assert back.count("甲") == 9000 and "截掉" not in back                                          # 技能正文没有被当成普通结果截断
    assert [e["tool"] for e in ev if e["type"] == "trace" and e["kind"] == "tool"] == ["load_skill"]


def test_skill_named_by_the_user_is_put_in_the_prompt_and_traced(monkeypatch):
    m, ev = Model(said("按演示技能：A")), []
    monkeypatch.setattr(agent, "_post", m)
    agent.run(ASK, agent_tools.build("alice"), ev.append, catalog=skills.catalog(), skill=skills.get("demo-skill"))
    sys = m.seen[0]["messages"][0]["content"]
    assert "用户为这个问题指定了技能「演示技能」" in sys and "第一条规则：只说 A。" in sys and "这里没有真数据" in sys
    assert "现在可用的技能" not in sys                                                               # 点名了就不再给目录
    assert {k: ev[0][k] for k in ("type", "kind", "label", "skill", "ms")} == {"type": "trace", "kind": "skill", "label": "用了技能：演示技能", "skill": "demo-skill", "ms": 0}
    assert "第一条规则：只说 A。" in ev[0]["result"]                                                 # 执行过程里能看到当时用的技能正文


def test_default_rule_still_forbids_trade_calls_and_skills_are_the_only_exception():
    assert "默认不要给出" in agent.SYSTEM and "唯一的例外是这次回答用了技能" in agent.SYSTEM and "按哪个技能的哪条规则" in agent.SYSTEM


# ---------------------------------------------------------------- 接口
def test_endpoints_list_skills_store_the_choice_and_reject_unknown_ones(client, with_admin, monkeypatch):
    import app.db as db

    with db.pool.connection() as conn:
        conn.execute("delete from chat_session")
    assert client.get("/api/agent/skills", auth=ALICE).status_code == 403
    assert client.get("/api/agent/skills", auth=ADMIN).json() == {"skills": skills.catalog()}
    m = Model(said("按演示技能：A"))
    monkeypatch.setattr(agent, "_post", m)
    assert client.post("/api/agent/chat", json={"message": "问", "skill": "nope"}, auth=ADMIN).status_code == 422
    ev = events(client.post("/api/agent/chat", json={"message": "演示一下", "skill": "demo-skill"}, auth=ADMIN))
    assert ev[-1]["text"] == "按演示技能：A" and "第一条规则" in m.seen[0]["messages"][0]["content"]
    got = client.get(f"/api/agent/sessions/{ev[0]['id']}", auth=ADMIN).json()["messages"]
    assert got[0]["skill"] == "demo-skill" and got[1]["skill"] is None and got[1]["trace"][0]["kind"] == "skill"
    r = client.get("/chat.html", auth=ADMIN).text
    assert "api/agent/skills" in r and "skmenu" in r


# ---------------------------------------------------------------- 仓位计算器
def test_position_size_matches_the_worked_example_and_rounds_down_to_a_lot():
    r = positioning.size(100000, 2, 20, stop_pct=10)
    assert (r["max_loss_allowed"], r["shares"], r["position_value"], r["loss_at_stop"], r["position_pct_of_equity"]) == (2000.0, 1000, 20000.0, 2000.0, 20.0)
    assert positioning.size(100000, 2, 20, stop=18)["shares"] == 1000                              # 给失效价和给失效距离是一回事
    r = positioning.size(100000, 2, 23.37, stop_pct=7)
    assert r["shares"] == 1200 and r["loss_at_stop"] <= 2000 and r["shares"] % 100 == 0           # 向下取整，绝不超预算
    assert positioning.size(1000, 1, 500, stop_pct=5)["shares"] == 0 and "买不了" in positioning.size(1000, 1, 500, stop_pct=5)["note"]


def test_position_size_checks_kelly_ceiling_and_whether_adding_stays_within_the_one_budget():
    r = positioning.size(100000, 2, 20, stop=18, kelly_pct=10, add_prices=[21, 22])
    assert r["kelly"]["position_within_kelly"] is False                                            # 仓位占 20%，超过 10% 的凯利上限
    a = r["addon_check"]
    assert a["within_budget"] is False and "摊平" in a["verdict"] and a["worst_case_loss"] == 3260.0 and a["budget"] == 2000.0
    ok = positioning.size(100000, 2, 20, stop_pct=1, add_prices=[20.0])
    assert ok["addon_check"]["within_budget"] is False                                             # 同价再买一份也是把风险翻倍


def test_position_size_refuses_missing_or_nonsense_inputs():
    for kw in ({}, {"stop": 18, "stop_pct": 10}, {"stop": 25}, {"stop": 0}, {"stop_pct": 0}, {"stop_pct": 100}):
        with pytest.raises(ValueError):
            positioning.size(100000, 2, 20, **kw)
    for args in ((0, 2, 20), (100000, 0, 20), (100000, 101, 20), (100000, 2, 0), ("很多", 2, 20), (True, 2, 20), (float("nan"), 2, 20)):
        with pytest.raises(ValueError):
            positioning.size(*args, stop_pct=10)
    with pytest.raises(ValueError):
        positioning.size(100000, 2, 20, stop_pct=10, add_prices=[21] * 11)
    assert "先问他" in str(pytest.raises(ValueError, positioning.size, 100000, 2, 20).value)       # 没给失效价：提示去问用户，而不是替他定


def test_position_and_breadth_tools_are_wired():
    tools = agent_tools.build("alice")
    assert tools["position_size"].fn({"equity": 100000, "risk_pct": 2, "entry": 20, "stop_pct": 10})["shares"] == 1000
    b = tools["calc_breadth"].fn({"up_count": 4320, "flat_count": 93, "down_count": 811})
    assert b["breadth_pct"] == 82.7 and b["band"].startswith("普涨") and b["total"] == 5224
    assert tools["calc_breadth"].fn({"up_count": 300, "down_count": 4700})["band"].startswith("普跌")
    assert tools["calc_breadth"].fn({"up_count": 2000, "down_count": 3000})["band"].startswith("25% ~ 50%")
    for bad in ({"up_count": "多", "down_count": 1}, {"up_count": 0, "down_count": 0}, {"up_count": -1, "down_count": 5}):
        with pytest.raises(ValueError):
            tools["calc_breadth"].fn(bad)
