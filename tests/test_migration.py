"""002 迁移：单用户时代已有的数据要完整保留、归到 t0，并且迁移后能多用户并存。"""
import os
from pathlib import Path

import psycopg
import pytest

MIG = Path(__file__).resolve().parent.parent / "migrations"


@pytest.fixture
def conn():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("需要 TEST_DATABASE_URL")
    assert "test" in psycopg.conninfo.conninfo_to_dict(url).get("dbname", "")
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("drop schema if exists mig_test cascade")
        c.execute("create schema mig_test")
        c.execute("set search_path to mig_test")
        yield c
        c.execute("drop schema mig_test cascade")


def test_existing_rows_move_to_t0_and_multi_user_then_works(conn):
    conn.execute((MIG / "001_init.sql").read_text(encoding="utf-8"))
    conn.execute("insert into trading_day(day, symbol, open_shares) values ('2026-11-20','旧数据',4000)")
    conn.execute("insert into trade(day, seq, kind, price, shares) values ('2026-11-20',1,'fo',10,100),('2026-11-20',2,'fc',11,100)")

    conn.execute((MIG / "002_multi_user.sql").read_text(encoding="utf-8"))

    assert conn.execute("select user_name, symbol from trading_day").fetchall() == [("t0", "旧数据")]
    assert conn.execute("select user_name, seq from trade order by seq").fetchall() == [("t0", 1), ("t0", 2)]

    # 迁移后别的用户可以有同一天
    conn.execute("insert into trading_day(user_name, day, symbol) values ('alice','2026-11-20','A')")
    conn.execute("insert into trade(user_name, day, seq, kind, price, shares) values ('alice','2026-11-20',1,'ro',9,100)")
    assert conn.execute("select count(*) from trading_day where day='2026-11-20'").fetchone()[0] == 2

    # 外键按 (用户, 日期) 联动：不能给不存在的 (用户, 日期) 挂成交
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("insert into trade(user_name, day, seq, kind, price, shares) values ('bob','2026-11-20',1,'fo',1,100)")
    # 删 alice 的这一天，只带走 alice 的成交
    conn.execute("delete from trading_day where user_name='alice'")
    assert conn.execute("select user_name from trade order by seq").fetchall() == [("t0",), ("t0",)]
    # 同一用户同一天序号不能重复
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("insert into trade(user_name, day, seq, kind, price, shares) values ('t0','2026-11-20',1,'fo',1,100)")


def test_003_per_symbol_keeps_legacy_rows_and_allows_many_stocks_per_day(conn):
    for f in ("001_init.sql", "002_multi_user.sql"):
        conn.execute((MIG / f).read_text(encoding="utf-8"))
    # 单股票时代留下的数据：一条有名字（带多余空格），一条没名字
    conn.execute("insert into trading_day(user_name, day, symbol) values ('t0','2026-11-20','  中文在线 '),('t0','2026-11-21',''),('alice','2026-11-20','')")
    conn.execute("insert into trade(user_name, day, seq, kind, price, shares) values "
                 "('t0','2026-11-20',1,'fo',10,100),('t0','2026-11-21',1,'ro',10,100),('alice','2026-11-20',1,'fo',5,100)")

    conn.execute((MIG / "003_per_symbol.sql").read_text(encoding="utf-8"))

    assert conn.execute("select user_name, day::text, symbol from trading_day order by user_name, day").fetchall() == [
        ("alice", "2026-11-20", "未命名"), ("t0", "2026-11-20", "中文在线"), ("t0", "2026-11-21", "未命名")]
    # 成交跟着所属的那条记录拿到了股票名
    assert conn.execute("select user_name, day::text, symbol from trade order by user_name, day").fetchall() == [
        ("alice", "2026-11-20", "未命名"), ("t0", "2026-11-20", "中文在线"), ("t0", "2026-11-21", "未命名")]

    # 同一天同一用户可以有多只股票
    conn.execute("insert into trading_day(user_name, symbol, day) values ('t0','示例科技','2026-11-20')")
    conn.execute("insert into trade(user_name, symbol, day, seq, kind, price, shares) values ('t0','示例科技','2026-11-20',1,'ro',9,100)")
    assert conn.execute("select count(*) from trading_day where user_name='t0' and day='2026-11-20'").fetchone()[0] == 2

    with pytest.raises(psycopg.errors.CheckViolation):          # 股票名不能为空
        conn.execute("insert into trading_day(user_name, symbol, day) values ('t0','   ','2026-11-22')")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):      # 成交必须挂在存在的 (用户, 股票, 日期) 上
        conn.execute("insert into trade(user_name, symbol, day, seq, kind, price, shares) values ('t0','没有这只','2026-11-20',1,'fo',1,100)")
    with pytest.raises(psycopg.errors.UniqueViolation):          # 同一股票同一天序号不能重复
        conn.execute("insert into trade(user_name, symbol, day, seq, kind, price, shares) values ('t0','示例科技','2026-11-20',1,'fo',1,100)")

    # 删一只股票的某天，只带走它自己的成交
    conn.execute("delete from trading_day where user_name='t0' and symbol='示例科技'")
    assert conn.execute("select count(*) from trade where user_name='t0' and day='2026-11-20'").fetchone()[0] == 1


def test_004_stock_table_turns_legacy_names_into_stocks_and_keys_records_by_code(conn):
    for f in ("001_init.sql", "002_multi_user.sql", "003_per_symbol.sql"):
        conn.execute((MIG / f).read_text(encoding="utf-8"))
    conn.execute("insert into trading_day(user_name, symbol, day) values ('t0','中文在线','2026-11-20'),('t0','中文在线','2026-11-21'),('alice','中文在线','2026-11-20')")
    conn.execute("insert into trade(user_name, symbol, day, seq, kind, price, shares) values "
                 "('t0','中文在线','2026-11-20',1,'fo',10,100),('t0','中文在线','2026-11-21',1,'ro',10,100),('alice','中文在线','2026-11-20',1,'fo',5,100)")

    conn.execute((MIG / "004_stock_table.sql").read_text(encoding="utf-8"))

    # 旧记录里的名称成了占位代码，每个用户各一条股票
    assert conn.execute("select user_name, code, name from stock order by user_name").fetchall() == [
        ("alice", "中文在线", "中文在线"), ("t0", "中文在线", "中文在线")]
    assert conn.execute("select user_name, code, day::text from trading_day order by user_name, day").fetchall() == [
        ("alice", "中文在线", "2026-11-20"), ("t0", "中文在线", "2026-11-20"), ("t0", "中文在线", "2026-11-21")]
    assert conn.execute("select count(*) from trade").fetchone()[0] == 3

    # 记录必须挂在已有的股票上
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("insert into trading_day(user_name, code, day) values ('t0','NOPE','2026-11-22')")
    # 股票内代码唯一；同代码在不同用户下各自一份
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("insert into stock(user_name, code, name) values ('t0','中文在线','重复')")
    conn.execute("insert into stock(user_name, code, name) values ('bob','中文在线','bob的')")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into stock(user_name, code, name) values ('t0','X','  ')")

    # 改代码会级联到记录和成交（之后可以把占位名称换成真正的代码）
    conn.execute("update stock set code = '300364' where user_name = 't0'")
    assert conn.execute("select distinct code from trading_day where user_name='t0'").fetchall() == [("300364",)]
    assert conn.execute("select distinct code from trade where user_name='t0'").fetchall() == [("300364",)]

    # 删股票 → 记录和成交一起走，别的用户不受影响
    conn.execute("delete from stock where user_name = 't0'")
    assert conn.execute("select count(*) from trading_day where user_name='t0'").fetchone()[0] == 0
    assert conn.execute("select count(*) from trade where user_name='t0'").fetchone()[0] == 0
    assert conn.execute("select count(*) from trading_day where user_name='alice'").fetchone()[0] == 1
    assert conn.execute("select count(*) from trade where user_name='alice'").fetchone()[0] == 1
