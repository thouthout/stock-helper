-- 多只股票：记录按 (用户, 股票名称, 日期) 区分，同一天可以有多只股票各一条。
-- 股票用名称区分（用户自己输入）。迁移前没填名称的旧记录统一叫"未命名"。

update trading_day set symbol = '未命名' where btrim(symbol) = '';
update trading_day set symbol = btrim(symbol) where symbol <> btrim(symbol);

alter table trade drop constraint trade_day_fkey;
alter table trade drop constraint trade_user_day_seq_key;
drop index trade_user_day_idx;
alter table trading_day drop constraint trading_day_pkey;

alter table trading_day add primary key (user_name, symbol, day);
alter table trading_day add constraint trading_day_symbol_check check (btrim(symbol) <> '');

alter table trade add column symbol text;
update trade t set symbol = d.symbol from trading_day d where d.user_name = t.user_name and d.day = t.day;
alter table trade alter column symbol set not null;

alter table trade add constraint trade_day_fkey
    foreign key (user_name, symbol, day) references trading_day (user_name, symbol, day) on delete cascade;
alter table trade add constraint trade_user_symbol_day_seq_key unique (user_name, symbol, day, seq);
create index trade_user_symbol_day_idx on trade (user_name, symbol, day);
create index trading_day_user_day_idx on trading_day (user_name, day);
