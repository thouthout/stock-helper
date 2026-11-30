-- 个人信息：昵称和头像（邮箱、电话在 006 里已经有了，现在本人也能改）。
-- 头像直接存在库里：页面上传前已经缩成 256×256 的小图（几十 KB），服务器只收 PNG / JPEG / WebP、不超过 200KB。
-- avatar_at 是头像更新时间，页面拿它当版本号拼在地址后面，换了头像不会被旧图挡住。
alter table account add column nickname    text not null default '';
alter table account add column avatar      bytea;
alter table account add column avatar_type text not null default '';
alter table account add column avatar_at   timestamptz;
