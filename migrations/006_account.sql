-- 账号从服务器上的白名单文件（users.conf）搬进数据库，支持"自己申请、管理员审批"。
-- status：pending 待审批 / active 可登录 / rejected 申请被拒 / disabled 被停用。只有 active 能登录。
-- role：admin 能看到「用户管理」、审批和管理账号；user 是普通用户。管理员也看不到别人的交易记录。
-- 原来 users.conf 里的账号在服务启动时导入（见 app/main.py 的 _bootstrap_accounts），密码哈希原样搬过来。
-- 邮箱、电话、申请说明都是申请人选填的，只有管理员在用户管理里能看到。
create table account (
    user_name     text primary key,
    password_hash text not null,
    status        text not null default 'pending' check (status in ('pending', 'active', 'rejected', 'disabled')),
    role          text not null default 'user' check (role in ('admin', 'user')),
    note          text not null default '',
    email         text not null default '',
    phone         text not null default '',
    register_ip   text not null default '',
    created_at    timestamptz not null default now(),
    decided_at    timestamptz,
    decided_by    text
);
create index account_status_idx on account (status, created_at);
