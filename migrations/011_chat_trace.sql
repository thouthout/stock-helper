-- AI 助手：每条回答旁边存一份「执行过程」——这次回答调了哪些工具、参数是什么、各花了多久、工具返回了什么（截短后）。
-- 只用来给用户事后核对，不会带回给模型。以前的回答没有这一项，是 null。
alter table chat_message add column trace jsonb;
