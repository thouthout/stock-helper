-- AI 助手：会话可以置顶；用户的消息可以带一张图片（粘贴 / 拖入 / 选择的截图）。
alter table chat_session add column pinned_at timestamptz;                 -- 置顶的时间；没置顶是 null。列表里置顶的排最前
alter table chat_message add column image bytea;                           -- 这条消息带的图片（页面已经缩小过，接口限制 180KB）
alter table chat_message add column image_type text;                       -- image/png、image/jpeg、image/webp：按文件头认出来的，不信客户端说的
alter table chat_message add constraint chat_message_image_check
    check ((image is null) = (image_type is null) and (image is null or role = 'user'));
