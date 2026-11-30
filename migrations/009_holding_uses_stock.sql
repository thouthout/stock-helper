-- 持仓和股票管理用同一套股票数据：持仓里的每只股票都必须在股票表里，名称只存在股票表。
-- 在「我的持仓」里加一只股票会同时加进股票表；股票还被持有时不能从股票管理里删。
insert into stock (user_name, code, name)
select user_name, code, name from holding
on conflict (user_name, code) do nothing;

alter table holding drop constraint holding_name_check;
alter table holding drop column name;
alter table holding add constraint holding_stock_fkey
    foreign key (user_name, code) references stock (user_name, code) on delete cascade on update cascade;
