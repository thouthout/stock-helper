-- AI 助手：用户发问题时可以用「/」指定一个技能。把选的技能名记在那条问题上，翻历史会话时能看到当时用的是哪个。
alter table chat_message add column skill text;
