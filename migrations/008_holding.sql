-- 我的持仓：每个用户当前持有的股票（持股数 + 成本价），一只股票一行；现价、市值、盈亏都是读取时用行情算的，不入库。
-- 手动录入、文件导入、图片识别三种来源都走同一个写入接口（/api/holdings/apply），source 记下这一行最后是怎么来的。
create table holding (
    user_name  text not null,
    code       text not null,                                  -- 6 位 A 股 / ETF 代码
    name       text not null,                                  -- 行情里的正式名称
    shares     integer not null check (shares > 0),
    cost_price numeric(12,4) not null,                         -- 成本价：用录入 / 导入的数，不自己重算（券商的摊薄成本可能是 0 或负数）
    source     text not null default 'manual' check (source in ('manual', 'import', 'ocr')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    primary key (user_name, code),
    constraint holding_code_check check (code ~ '^[0-9]{6}$'),
    constraint holding_name_check check (btrim(name) <> '')
);

-- 账户里的现金（选填）：填了才能算"持仓占总资产多少"
alter table account add column cash numeric(16,2) check (cash is null or cash >= 0);
