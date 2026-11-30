"""账号：密码哈希、用户名规则、从旧白名单文件导入。只用标准库。

账号现在存在数据库的 account 表里（见 migrations/006_account.sql）：自己申请 → 管理员审批 → 才能登录。
以前的白名单文件 users.conf（每行 用户名:scrypt$N$r$p$盐(hex)$哈希(hex)）只在第一次启动时读一次，把里面的账号导入数据库，之后不再使用。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets

log = logging.getLogger("t0journal.accounts")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
N, R, P = 2**14, 8, 1          # scrypt 参数：约 16MB 内存、几十毫秒一次
MIN_PASSWORD = 8


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name))


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=N, r=R, p=P, dklen=32)
    return f"scrypt${N}${R}${P}${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, h = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
        return hmac.compare_digest(calc, bytes.fromhex(h))
    except Exception:
        return False


def parse_users(text: str) -> dict[str, str]:
    users: dict[str, str] = {}
    for i, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, stored = line.partition(":")
        name = name.strip()
        if not sep or not valid_name(name) or not stored.startswith("scrypt$"):
            log.warning("users 文件第 %d 行格式不对，已忽略", i)
            continue
        if name in users:
            log.warning("users 文件里 %s 重复，只用第一条", name)
            continue
        users[name] = stored.strip()
    return users


RESERVED = {"t0", "admin", "administrator", "root", "system", "guest", "test", "null", "me"}   # t0 是单用户时代历史数据的归属名，不能让人注册走
STATUS_NAME = {"pending": "待审批", "active": "正常", "rejected": "已拒绝", "disabled": "已停用"}
ROLE_NAME = {"admin": "管理员", "user": "普通用户"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9 -]{4,18}[0-9]$")


def fingerprint(stored: str) -> str:
    """密码哈希的指纹：改密码后，用旧哈希签发的会话立刻失效。"""
    return hashlib.sha256(stored.encode()).hexdigest()[:16]
