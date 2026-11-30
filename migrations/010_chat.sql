-- AI 助手的历史对话：一个会话一行，会话里的每条消息一行。按账号隔离。
-- 只存用户的问题和助手的回答（文字）；工具调用的中间过程不存，下次接着问时由模型重新取数。
create table chat_session (
    id         bigserial primary key,
    user_name  text not null,
    title      text not null,                                   -- 第一句问题的开头，列表里显示用
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),              -- 最后一次有消息的时间，列表按它排
    constraint chat_session_title_check check (btrim(title) <> '')
);
create index chat_session_user_idx on chat_session (user_name, updated_at desc);

create table chat_message (
    id         bigserial primary key,
    session_id bigint not null references chat_session (id) on delete cascade,
    role       text not null check (role in ('user', 'assistant')),
    content    text not null,
    created_at timestamptz not null default now()
);
create index chat_message_session_idx on chat_message (session_id, id);
