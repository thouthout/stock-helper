-- 浏览器登录会话：登录页登录后服务器发一个随机令牌放进 Cookie，这里只存令牌的 sha256，不存令牌本身。
-- 退出登录 = 删掉这一行，令牌立刻作废；fingerprint 是账号密码哈希的指纹，改密码/删账号后旧会话自动失效。
create table login_session (
    token_hash  text primary key,
    user_name   text not null,
    fingerprint text not null,
    created_at  timestamptz not null default now(),
    expires_at  timestamptz not null,
    user_agent  text not null default ''
);
create index login_session_user_idx on login_session (user_name);
create index login_session_expires_idx on login_session (expires_at);
