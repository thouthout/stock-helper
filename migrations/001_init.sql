-- 做T 复盘库：一天一条 trading_day，当天每笔成交一条 trade。
-- 盈亏、违规等指标不入库，读取时由 app/calc.py 从成交记录算出，规则改了历史也能重算。

create table trading_day (
    day          date primary key,                        -- 交易日（客户端本地日期）
    symbol       text not null default '',                -- 做T 标的名称
    open_price   numeric(12,3) check (open_price  is null or open_price  > 0),
    close_price  numeric(12,3) check (close_price is null or close_price > 0),
    open_shares  integer not null default 0 check (open_shares >= 0),   -- 开盘时持股（底仓）
    settings     jsonb not null default '{}'::jsonb,      -- 当天规则快照：止损距离、日预算、笔数上限、计划股数等
    review_note  text not null default '',                -- 复盘笔记
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

create table trade (
    id        bigserial primary key,
    day       date not null references trading_day(day) on delete cascade,
    seq       integer not null check (seq >= 1),          -- 当天第几笔，由服务端按提交顺序编号
    kind      text not null check (kind in ('fo','fc','ro','rc')),
                                                           -- fo 正T 买入 / fc 正T 卖出平仓 / ro 反T 卖出 / rc 反T 买回平仓
    price     numeric(12,3) not null check (price > 0),
    shares    integer not null check (shares > 0),
    traded_at timestamptz,                                -- 可选：成交时间
    note      text not null default '',
    unique (day, seq)
);

create index trade_day_idx on trade (day);
