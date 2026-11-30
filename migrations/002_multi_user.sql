-- 多用户：每条记录归属一个用户名（来自白名单账号），不同用户的数据互不可见。
-- 迁移前库里已有的数据都是单用户时代的，统一归到 't0'（原来的唯一账号）。

alter table trade drop constraint trade_day_fkey;
alter table trade drop constraint trade_day_seq_key;
drop index trade_day_idx;
alter table trading_day drop constraint trading_day_pkey;

alter table trading_day add column user_name text;
update trading_day set user_name = 't0';
alter table trading_day alter column user_name set not null;
alter table trading_day add primary key (user_name, day);

alter table trade add column user_name text;
update trade set user_name = 't0';
alter table trade alter column user_name set not null;
alter table trade add constraint trade_day_fkey
    foreign key (user_name, day) references trading_day (user_name, day) on delete cascade;
alter table trade add constraint trade_user_day_seq_key unique (user_name, day, seq);
create index trade_user_day_idx on trade (user_name, day);
