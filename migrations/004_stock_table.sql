-- 股票管理：每个用户一张自己的股票表（代码 + 名称）；交易记录改用"股票代码"做主键，名称只存在股票表里。
-- 记录必须挂在股票表里已有的股票上；删除股票会连带删除它的记录（接口层会先要求确认）。

create table stock (
    user_name  text not null,
    code       text not null,                           -- 股票代码，如 300364
    name       text not null,                           -- 股票名称，如 中文在线
    created_at timestamptz not null default now(),
    primary key (user_name, code),
    constraint stock_code_check check (btrim(code) <> ''),
    constraint stock_name_check check (btrim(name) <> '')
);

-- 迁移前的记录只有"股票名称"（003 的 symbol），没有代码：先把名称当代码占位建好股票，
-- 之后可以在股票管理里删掉重建，或直接改库里的代码（外键是 on update cascade）。
insert into stock (user_name, code, name)
select distinct user_name, symbol, symbol from trading_day;

alter table trade drop constraint trade_day_fkey;
alter table trade drop constraint trade_user_symbol_day_seq_key;
drop index trade_user_symbol_day_idx;

alter table trading_day rename column symbol to code;
alter table trade rename column symbol to code;
alter table trading_day rename constraint trading_day_symbol_check to trading_day_code_check;

alter table trading_day add constraint trading_day_stock_fkey
    foreign key (user_name, code) references stock (user_name, code) on delete cascade on update cascade;
alter table trade add constraint trade_day_fkey
    foreign key (user_name, code, day) references trading_day (user_name, code, day) on delete cascade on update cascade;
alter table trade add constraint trade_user_code_day_seq_key unique (user_name, code, day, seq);
create index trade_user_code_day_idx on trade (user_name, code, day);
