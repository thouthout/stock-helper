"""做T 复盘后端：FastAPI + PostgreSQL。

后端自己做登录：账号在数据库的 account 表里，自己申请、管理员审批通过后才能进；每个账号只能看到自己的数据。
nginx 只负责 HTTPS 和转发，不再做认证；服务只监听本机 127.0.0.1。
接口按"一天一条记录、整条覆盖保存"设计，页面每次改动都 PUT 当天的完整快照，幂等。
"""
from __future__ import annotations

import base64
import csv
import hmac
import io
import json
import logging
import os
import queue
import re
import secrets
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Iterator, Literal
from urllib.parse import quote as urlquote

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StringConstraints, field_validator
from starlette.concurrency import run_in_threadpool

from . import accounts, agent, agent_tools, calc, db, holdings, klines, market, quotes, vision
from . import fundflow
from . import shareholders
from . import chips
from . import similar
from . import volcmp
from . import swing
from . import limits
from . import skills
from . import search as stock_search

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("t0journal")
STATIC = Path(__file__).resolve().parent.parent / "static"

USERS_FILE = Path(os.environ.get("T0_USERS_FILE", "/opt/t0journal/users.conf"))     # 旧的白名单文件：只在账号表还是空的时候导入一次
ADMIN_NAME = os.environ.get("T0_ADMIN", "admin").strip().lower()                   # 默认管理员：导入时设为管理员；一个管理员都没有时也用它兜底


def _bootstrap_accounts() -> None:
    """启动时做两件事：①账号表是空的就把旧白名单文件里的账号原样导入（密码不变，直接可登录）；
    ②如果一个可用的管理员都没有，而默认管理员账号存在，就把它设成管理员——保证总有人能进「用户管理」。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            if conn.execute("select count(*) as n from account").fetchone()["n"] == 0 and USERS_FILE.exists():
                old = accounts.parse_users(USERS_FILE.read_text(encoding="utf-8"))
                for name, stored in old.items():
                    conn.execute("insert into account(user_name, password_hash, status, role, note, decided_at, decided_by) "
                                 "values (%s, %s, 'active', %s, '从白名单文件导入', now(), 'import')",
                                 (name, stored, "admin" if name == ADMIN_NAME else "user"))
                log.info("已从 %s 导入 %d 个账号", USERS_FILE, len(old))
            if not conn.execute("select 1 from account where role = 'admin' and status = 'active' limit 1").fetchone():
                got = conn.execute("update account set role = 'admin', status = 'active' where user_name = %s returning user_name", (ADMIN_NAME,)).fetchone()
                if got:
                    log.warning("没有可用的管理员，已把 %s 设为管理员", ADMIN_NAME)
                else:
                    log.warning("没有可用的管理员，默认管理员 %s 也不存在：用 python -m app.users add %s --admin 建一个", ADMIN_NAME, ADMIN_NAME)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.open_pool()
    db.migrate()
    _bootstrap_accounts()
    swing.start_auto()
    yield
    db.close_pool()


docs = os.environ.get("T0_DOCS") == "1"
app = FastAPI(
    title="t0-journal",
    lifespan=lifespan,
    docs_url="/api/docs" if docs else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if docs else None,
)


# ---------------------------------------------------------------- 安全中间件
@app.middleware("http")
async def guard(request: Request, call_next):
    # 写接口只收 JSON：跨站表单/纯文本请求过不了，顺带挡掉 CSRF
    if request.method in ("PUT", "POST", "PATCH") and not request.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    path = request.url.path
    if resp.status_code == 200 and "v" in request.query_params and (path.endswith(".js") or path.endswith("/avatar")):
        # 带版本号的脚本和头像（x.js?v=内容哈希、avatar?v=更新时间）：内容一变地址就变，所以可以让浏览器长期缓存、再打开页面时一个请求都不用发。
        # private：只存在这个人自己的浏览器里，不进中间的共享缓存。脚本里没有任何个人数据；头像是本人（或管理员）已经看过的图。
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    elif path.startswith("/api/") or resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers["Cache-Control"] = "no-store"      # 接口和页面都不许缓存：退出后点"后退"，浏览器不能再拿缓存里的旧页面给人看，必须重新问服务器（没登录就跳登录页）
    else:
        resp.headers["Cache-Control"] = "no-cache"      # 不带版本号直接请求的脚本：每次都向服务器确认有没有更新（没变就 304）
    return resp


# ---------------------------------------------------------------- 登录
# 浏览器：登录页 + 会话 Cookie。会话存在服务器（只存令牌的哈希），退出就是删掉那一行，令牌立刻作废。
# 脚本 / curl：仍然可以用 HTTP Basic（账号密码），没有 Cookie。
# 为什么浏览器不能再用 Basic：浏览器会把 Basic 的密码缓存到关浏览器为止，网页没办法让它忘记，"退出"就成了假的；
# 所以带 Sec-Fetch-* 头的请求（只有浏览器会带，网页脚本伪造不了）一律忽略 Authorization 头，只认 Cookie。
SESSION_COOKIE, SESSION_DAYS = "t0session", 30
ADMIN_PAGES = {"/users.html", "/chat.html"}                     # 只有管理员能打开的页面；对应的接口都在 /api/admin/ 下，另有 require_admin 把关
PUBLIC_PATHS = {"/api/health", "/login.html", "/api/login", "/api/logout", "/loginnext.js", "/nav.js", "/register.html", "/api/register"}   # nav.js 里是"401 就跳登录页"的逻辑，没登录时也必须能加载，否则旧页面会卡在半截
FAIL_LIMIT, FAIL_WINDOW, CACHE_TTL = 8, 600, 300
_secret = secrets.token_bytes(32)
_cache: dict[bytes, tuple[str, str, float]] = {}        # Basic 校验通过的缓存：(账号, 当时的密码哈希, 过期时间)。scrypt 每次几十毫秒，不能每个请求都算
_fails: dict[str, list[float]] = {}
_fail_lock = threading.Lock()
_DUMMY = accounts.hash_password("x" * 16)        # 账号不存在时也跑一遍校验，免得靠耗时猜出哪些账号存在


_fp = accounts.fingerprint          # 账号密码哈希的指纹：改密码后，用旧哈希签发的会话和缓存立刻失效


def _account(name: str) -> dict[str, Any] | None:
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        return conn.execute("select user_name, password_hash, status, role from account where user_name = %s", (name,)).fetchone()


# 每个账号所有接口加起来每分钟最多 API_LIMIT 次。正常使用远远到不了：做T助手每 5 秒取一次行情是 12 次/分钟，K 线页每 10 秒 4 个请求是 24 次/分钟，
# 同时开五六个页面也就一两百。行情类接口另有更细的限制（见 QUOTE_LIMIT）。nginx 那边还有一层按 IP 的限速（deploy/nginx-t0journal-ratelimit.conf）。
API_LIMIT, API_WINDOW = 300, 60.0
_api_hits: dict[str, deque[float]] = {}
_api_lock = threading.Lock()


def _api_rate(user: str, now: float) -> int:
    """返回 0 表示放行；否则返回还要等几秒。被拒绝的请求不计数，所以停下来等一会儿就能恢复。"""
    with _api_lock:
        dq = _api_hits.setdefault(user, deque())
        while dq and now - dq[0] >= API_WINDOW:
            dq.popleft()
        if len(dq) >= API_LIMIT:
            return max(1, int(API_WINDOW - (now - dq[0])) + 1)
        dq.append(now)
        return 0


def _is_locked(ip: str, now: float) -> bool:
    with _fail_lock:
        recent = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        if recent:
            _fails[ip] = recent
        else:
            _fails.pop(ip, None)
        return len(recent) >= FAIL_LIMIT


def _add_fail(ip: str, now: float) -> None:
    with _fail_lock:
        _fails.setdefault(ip, []).append(now)
    log.info("登录失败 ip=%s", ip)


def _basic_user(auth_header: str, now: float) -> tuple[str, str] | None:
    """HTTP Basic（脚本/curl 用）→ (账号, 角色)。密码校验通过的结果缓存 5 分钟；每次仍查一下账号表：
    账号被停用、删除或改了密码，缓存立刻作废。只有状态是 active 的账号能通过。"""
    key = hmac.new(_secret, auth_header.encode(), sha256).digest()
    hit = _cache.get(key)
    if hit and hit[2] > now:
        acc = _account(hit[0])
        if acc and acc["status"] == "active" and acc["password_hash"] == hit[1]:
            return acc["user_name"], acc["role"]
    try:
        raw = base64.b64decode(auth_header[6:].strip(), validate=True).decode("utf-8")
    except Exception:
        return None
    name, _, pw = raw.partition(":")
    name = name.strip().lower()
    acc = _account(name) if accounts.valid_name(name) else None
    stored = acc["password_hash"] if acc else None
    ok = accounts.verify_password(pw, stored or _DUMMY) and acc is not None and acc["status"] == "active"
    if not ok:
        return None
    if len(_cache) > 1000:
        for k in [k for k, v in _cache.items() if v[2] <= now]:
            _cache.pop(k, None)
    _cache[key] = (name, stored, now + CACHE_TTL)  # type: ignore[arg-type]
    return name, acc["role"]  # type: ignore[index]


def _token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _session_user(token: str) -> tuple[str, str] | None:
    """Cookie 里的会话令牌 → (账号, 角色)。令牌不存在/过期、账号被删或被停用、密码改过，都返回 None。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        row = conn.execute("select s.user_name, s.fingerprint, a.password_hash, a.role from login_session s "
                           "join account a on a.user_name = s.user_name and a.status = 'active' "
                           "where s.token_hash = %s and s.expires_at > now()", (_token_hash(token),)).fetchone()
    if not row or _fp(row["password_hash"]) != row["fingerprint"]:
        return None
    return row["user_name"], row["role"]


def _prefix(request: Request) -> str:
    """nginx 把应用挂在 /stock/t0/ 下，并带上 X-Forwarded-Prefix；Cookie 的 Path 必须是这个前缀，页面和接口才都带得上。"""
    p = request.headers.get("x-forwarded-prefix", "").strip().rstrip("/")
    return p if re.fullmatch(r"(/[A-Za-z0-9_-]+)*", p) else ""


def _set_session_cookie(resp: Response, request: Request, value: str, max_age: int) -> None:
    resp.set_cookie(SESSION_COOKIE, value, max_age=max_age, path=_prefix(request) + "/", httponly=True, samesite="lax",
                    secure=request.url.scheme == "https")


def _login_redirect(request: Request) -> Response:
    """没登录就打开页面：跳到登录页（相对地址，挂在任何前缀下都对），登录后回到原来的页面。"""
    seg = request.url.path.rsplit("/", 1)[-1]
    nxt = (seg + ("?" + request.url.query if request.url.query else "")) if re.fullmatch(r"[a-z]+\.html", seg) else ""
    return Response(status_code=302, headers={"Location": "login.html" + ("?next=" + urlquote(nxt, safe="") if nxt else ""), "Cache-Control": "no-store"})


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS:                       # 登录页、登录/退出接口、探活
        return await call_next(request)
    ip = request.client.host if request.client else "?"
    now = time.time()
    user = None
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        user = await run_in_threadpool(_session_user, token)
    header = request.headers.get("authorization", "")
    from_browser = "sec-fetch-site" in request.headers or "sec-fetch-mode" in request.headers
    if user is None and not from_browser and header[:6].lower() == "basic ":
        if _is_locked(ip, now):
            return JSONResponse({"detail": "尝试次数过多，请 10 分钟后再试"}, status_code=429, headers={"Retry-After": str(FAIL_WINDOW)})
        user = await run_in_threadpool(_basic_user, header, now)
        if user is None:
            _add_fail(ip, now)
    if user is None:
        if request.method == "GET" and not path.startswith("/api/") and "text/html" in request.headers.get("accept", ""):
            return _login_redirect(request)
        return JSONResponse({"detail": "需要登录"}, status_code=401)    # 故意不带 WWW-Authenticate：不然浏览器会弹它自带的账号密码框
    request.state.user, request.state.role = user
    if path.startswith("/api/"):                              # 每个账号所有接口合计的限速（兜底：页面 bug 循环请求、脚本失控）
        wait = _api_rate(user[0], time.monotonic())
        if wait:
            return JSONResponse({"detail": f"请求太频繁了（每分钟最多 {API_LIMIT} 次），{wait} 秒后再试"}, status_code=429,
                                headers={"Retry-After": str(wait), "Cache-Control": "no-store"})
    if path in ADMIN_PAGES and request.state.role != "admin":      # 普通用户直接敲地址也进不去用户管理页
        return Response(status_code=302, headers={"Location": "./", "Cache-Control": "no-store"})
    return await call_next(request)


def current_user(request: Request) -> str:
    return request.state.user


def require_admin(request: Request) -> str:
    """只有管理员能调用的接口用这个依赖；返回管理员自己的账号名。"""
    if getattr(request.state, "role", "") != "admin":
        raise HTTPException(403, "只有管理员可以操作")
    return request.state.user


# ---------------------------------------------------------------- 模型
Price = Decimal
NO_CTRL = r"^[^\x00-\x1f\x7f]+$"

# 新增股票时的严格格式：代码 1~20 位字母/数字/点/减号，统一转成大写；名称 1~50 个字符
NewCode = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=20,
                                           pattern=r"^[A-Za-z0-9][A-Za-z0-9.\-]*$")]
StockName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50, pattern=NO_CTRL)]
# 读取/保存记录时的宽松格式：只要求非空、不超长、无控制字符（迁移留下的占位代码可能是中文名称）
CodeRef = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50, pattern=NO_CTRL)]


def _code(s: str) -> str:
    s = s.strip()
    if not s or len(s) > 50 or any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise HTTPException(422, "股票代码不合法（1~50 个字符，不能有控制字符）")
    return s


class StockIn(BaseModel):
    code: NewCode
    name: StockName | None = None          # 不用填：名称以行情查到的为准（见 _resolve_stock）


class TradeIn(BaseModel):
    kind: Literal["fo", "fc", "ro", "rc"]
    price: Price = Field(gt=0, max_digits=12, decimal_places=3)
    shares: int = Field(gt=0, le=100_000_000)
    traded_at: datetime | None = None
    note: str = Field("", max_length=500)


class DayIn(BaseModel):
    code: CodeRef
    open_price: Price | None = Field(None, gt=0, max_digits=12, decimal_places=3)
    close_price: Price | None = Field(None, gt=0, max_digits=12, decimal_places=3)
    open_shares: int = Field(0, ge=0, le=100_000_000)
    settings: dict[str, Any] = Field(default_factory=dict)
    review_note: str = Field("", max_length=20000)
    trades: list[TradeIn] = Field(default_factory=list, max_length=300)

    @field_validator("settings")
    @classmethod
    def _small(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v, ensure_ascii=False)) > 20000:
            raise ValueError("settings too large")
        return v


def _check_day(d: date) -> date:
    if d < date(2000, 1, 1) or d > date.today() + timedelta(days=2):
        raise HTTPException(422, "日期超出范围")
    return d


# ---------------------------------------------------------------- 取数（所有查询都带 user_name）
def _f(x: Decimal | None) -> float | None:
    return None if x is None else float(x)


def _day_out(row: dict[str, Any], trades: list[dict[str, Any]], full: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "day": row["day"].isoformat(),
        "code": row["code"],
        "name": row["stock_name"],
        "open_price": _f(row["open_price"]),
        "close_price": _f(row["close_price"]),
        "open_shares": row["open_shares"],
        "n_trades": len(trades),
        "analysis": calc.analyze(row["open_shares"], row["close_price"], row["settings"], trades),
        "updated_at": row["updated_at"].isoformat(),
    }
    if full:
        out["settings"] = row["settings"]
        out["review_note"] = row["review_note"]
        out["created_at"] = row["created_at"].isoformat()
        out["trades"] = [
            {"seq": t["seq"], "kind": t["kind"], "kind_name": calc.KIND_NAME[t["kind"]], "price": _f(t["price"]),
             "shares": t["shares"], "traded_at": t["traded_at"].isoformat() if t["traded_at"] else None, "note": t["note"]}
            for t in trades
        ]
    else:
        out["has_note"] = bool(row["review_note"].strip())
    return out


_DAY_SELECT = ("select d.*, s.name as stock_name from trading_day d "
               "join stock s on s.user_name = d.user_name and s.code = d.code ")


def _load_days(conn, user: str, code: str | None, date_from: date | None, date_to: date | None,
               limit: int, offset: int = 0, full: bool = False):
    rows = conn.execute(
        _DAY_SELECT + "where d.user_name = %(u)s and (%(c)s::text is null or d.code = %(c)s) "
        "and (%(a)s::date is null or d.day >= %(a)s) and (%(b)s::date is null or d.day <= %(b)s) "
        "order by d.day desc, d.code limit %(l)s offset %(o)s",
        {"u": user, "c": code, "a": date_from, "b": date_to, "l": limit, "o": offset},
    ).fetchall()
    by_key: dict[tuple[str, date], list[dict[str, Any]]] = {(r["code"], r["day"]): [] for r in rows}
    if rows:
        for t in conn.execute(
            "select * from trade where user_name = %s and day = any(%s) and code = any(%s) order by day, code, seq",
            (user, sorted({r["day"] for r in rows}), sorted({r["code"] for r in rows})),
        ):
            k = (t["code"], t["day"])
            if k in by_key:
                by_key[k].append(t)
    return [_day_out(r, by_key[(r["code"], r["day"])], full) for r in rows]


def _stock_out(r: dict[str, Any]) -> dict[str, Any]:
    return {"code": r["code"], "name": r["name"], "created_at": r["created_at"].isoformat(),
            "days": int(r["days"]), "n_trades": int(r["n_trades"]),
            "last_day": r["last_day"].isoformat() if r["last_day"] else None,
            "held_shares": int(r["held_shares"]) if r.get("held_shares") else 0}        # 「我的持仓」里持有多少股，没持有是 0


_STOCK_SELECT = (
    "select s.code, s.name, s.created_at, "
    "(select count(*) from trading_day d where d.user_name = s.user_name and d.code = s.code) as days, "
    "(select count(*) from trade t where t.user_name = s.user_name and t.code = s.code) as n_trades, "
    "(select max(d.day) from trading_day d where d.user_name = s.user_name and d.code = s.code) as last_day, "
    "(select h.shares from holding h where h.user_name = s.user_name and h.code = s.code) as held_shares "
    "from stock s where s.user_name = %s ")


# ---------------------------------------------------------------- 接口
# 记录按 (账号, 股票代码, 日期) 区分：GET/DELETE 用 ?code=，PUT 用请求体里的 code。
# 列表、统计、导出的 code 可不传，不传 = 这个账号的全部股票。股票必须先在"股票管理"里添加。
CodeQ = Annotated[str, Query(min_length=1, max_length=50, description="股票代码")]


@app.get("/api/health")
def health():
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        conn.execute("select 1")
    return {"ok": True}


def _me_payload(user: str, role: str) -> dict[str, Any]:
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        acc = conn.execute("select nickname, avatar_at from account where user_name = %s", (user,)).fetchone() or {}
        out: dict[str, Any] = {"user": user, "role": role, "nickname": acc.get("nickname", ""),
                               "avatar": _avatar_version(acc.get("avatar_at"))}        # avatar：没有头像是 null，有就是版本号（拼在 api/avatar?v= 后面）
        if role == "admin":                                   # 菜单上的角标：还有几个申请等着审批
            out["pending"] = conn.execute("select count(*) as n from account where status = 'pending'").fetchone()["n"]
    return out


@app.get("/api/me")
def me(request: Request, user: str = Depends(current_user)):
    return _me_payload(user, request.state.role)


class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


NOT_ACTIVE_MSG = {"pending": "账号还在等管理员审批，通过后才能登录", "rejected": "这个账号的申请没有通过，如有疑问请联系管理员",
                  "disabled": "这个账号已被停用，请联系管理员"}


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else "?"
    now = time.time()
    if _is_locked(ip, now):
        raise HTTPException(429, "尝试次数过多，请 10 分钟后再试", headers={"Retry-After": str(FAIL_WINDOW)})
    name = body.username.strip().lower()
    acc = _account(name) if accounts.valid_name(name) else None
    stored = acc["password_hash"] if acc else None
    if not (accounts.verify_password(body.password, stored or _DUMMY) and acc is not None):
        _add_fail(ip, now)
        raise HTTPException(401, "账号或密码不对")
    if acc["status"] != "active":                             # 密码对了才告诉他账号处在什么状态：不让人拿用户名来试探
        raise HTTPException(403, NOT_ACTIVE_MSG[acc["status"]])
    token = secrets.token_urlsafe(32)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        conn.execute("delete from login_session where expires_at < now()")                # 顺手清掉过期的
        conn.execute("insert into login_session(token_hash, user_name, fingerprint, expires_at, user_agent) "
                     "values (%s, %s, %s, now() + make_interval(days => %s), %s)",
                     (_token_hash(token), name, _fp(stored), SESSION_DAYS, request.headers.get("user-agent", "")[:200]))
    resp = JSONResponse({"user": name, "role": acc["role"]})
    _set_session_cookie(resp, request, token, SESSION_DAYS * 86400)
    return resp


# 选填的短文本（申请说明、邮箱、电话）：去掉首尾空格、最多 200 字、不许有控制字符
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$")]


# ---- 个人信息：昵称、邮箱、电话、头像，都是本人自己改；用户名不能改（数据都挂在用户名上）
AVATAR_MAX = 150 * 1024          # 转成 base64 放进 JSON 后约 200KB，要小于 nginx 的 client_max_body_size 256k
AVATAR_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))


def _avatar_version(at: datetime | None) -> str | None:
    return format(int(at.timestamp() * 1000), "x") if at else None


def _image_type(data: bytes) -> str | None:
    """只认 PNG / JPEG / WebP，按文件头判断，不信客户端说的类型。SVG 之类能带脚本的格式一律不收。"""
    for magic, mime in AVATAR_MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _profile(conn, user: str) -> dict[str, Any]:
    r = conn.execute("select user_name, role, nickname, email, phone, created_at, avatar_at from account where user_name = %s", (user,)).fetchone()
    return {"user": r["user_name"], "role": r["role"], "nickname": r["nickname"], "email": r["email"], "phone": r["phone"],
            "created_at": r["created_at"].isoformat(), "avatar": _avatar_version(r["avatar_at"])}


class ProfileIn(BaseModel):
    nickname: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20, pattern=r"^[^\x00-\x1f\x7f]*$")] = ""
    email: Short = ""
    phone: Short = ""


@app.get("/api/profile")
def get_profile(user: str = Depends(current_user)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        return _profile(conn, user)


@app.put("/api/profile")
def put_profile(body: ProfileIn, user: str = Depends(current_user)):
    if body.email and (len(body.email) > 100 or not accounts.EMAIL_RE.match(body.email)):
        raise HTTPException(422, "邮箱格式不对（不想填可以留空）")
    if body.phone and not accounts.PHONE_RE.match(body.phone):
        raise HTTPException(422, "电话格式不对（不想填可以留空）")
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        conn.execute("update account set nickname = %s, email = %s, phone = %s where user_name = %s", (body.nickname, body.email, body.phone, user))
        return _profile(conn, user)


class AvatarIn(BaseModel):
    data: str = Field(max_length=AVATAR_MAX * 2)          # data:image/...;base64,xxxx（页面已经缩成小图）；写接口统一只收 JSON，所以不用表单上传


@app.post("/api/profile/avatar")
def put_avatar(body: AvatarIn, user: str = Depends(current_user)):
    m = re.fullmatch(r"data:image/[a-z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)", body.data)
    try:
        raw = base64.b64decode(m.group(1), validate=False) if m else b""
    except Exception:
        raw = b""
    mime = _image_type(raw)
    if not raw or mime is None:
        raise HTTPException(422, "头像要是 PNG、JPG 或 WebP 图片")
    if len(raw) > AVATAR_MAX:
        raise HTTPException(413, "头像太大了（最多 150KB），请换一张小一点的")
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        conn.execute("update account set avatar = %s, avatar_type = %s, avatar_at = now() where user_name = %s", (raw, mime, user))
        return _profile(conn, user)


@app.delete("/api/profile/avatar")
def delete_avatar(user: str = Depends(current_user)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        conn.execute("update account set avatar = null, avatar_type = '', avatar_at = null where user_name = %s", (user,))
        return _profile(conn, user)


@app.get("/api/avatar")
def get_avatar(user: str = Depends(current_user)):
    """自己的头像。只按库里记下的图片类型返回，配合全站的 nosniff，浏览器不会把它当成别的东西执行。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        r = conn.execute("select avatar, avatar_type from account where user_name = %s", (user,)).fetchone()
    if not r or r["avatar"] is None:
        raise HTTPException(404, "还没有头像")
    return Response(content=bytes(r["avatar"]), media_type=r["avatar_type"], headers={"Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'"})


class ChangePasswordIn(BaseModel):
    old_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


@app.post("/api/password")
def change_password(body: ChangePasswordIn, request: Request, user: str = Depends(current_user)):
    """自己改密码：要先输对旧密码。改完后这个账号在别的设备上的登录全部失效，当前这个浏览器保持登录。
    旧密码输错和登录失败算在同一个按 IP 的次数里：拿着一个没锁屏的浏览器也不能无限猜旧密码。"""
    ip = request.client.host if request.client else "?"
    now = time.time()
    if _is_locked(ip, now):
        raise HTTPException(429, "尝试次数过多，请 10 分钟后再试", headers={"Retry-After": str(FAIL_WINDOW)})
    acc = _account(user)
    if not acc or not accounts.verify_password(body.old_password, acc["password_hash"]):
        _add_fail(ip, now)
        raise HTTPException(403, "旧密码不对")
    if len(body.new_password) < accounts.MIN_PASSWORD:
        raise HTTPException(422, f"新密码至少 {accounts.MIN_PASSWORD} 位")
    if body.new_password == body.old_password:
        raise HTTPException(422, "新密码不能和旧密码一样")
    stored = accounts.hash_password(body.new_password)
    token = request.cookies.get(SESSION_COOKIE)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            conn.execute("update account set password_hash = %s where user_name = %s", (stored, user))
            if token:                                             # 当前会话换成新密码的指纹，继续有效；其余会话删掉
                conn.execute("delete from login_session where user_name = %s and token_hash <> %s", (user, _token_hash(token)))
                conn.execute("update login_session set fingerprint = %s where user_name = %s and token_hash = %s", (_fp(stored), user, _token_hash(token)))
            else:
                conn.execute("delete from login_session where user_name = %s", (user,))
    log.info("改密码 user=%s", user)
    return {"ok": True}


# ---- 申请账号（公开接口，没登录也能调用）：提交后是"待审批"，管理员通过了才能登录
# 防刷：同一个 IP 每小时最多申请 REG_LIMIT 次；待审批的申请总数到 PENDING_MAX 就暂停接受，等管理员处理。
REG_LIMIT, REG_WINDOW, PENDING_MAX = 10, 3600.0, 50
_reg_hits: dict[str, deque[float]] = {}
_reg_lock = threading.Lock()


class RegisterIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    note: Short = ""                    # 申请说明、邮箱、电话都是选填
    email: Short = ""
    phone: Short = ""


def _reg_rate(ip: str, now: float) -> int:
    with _reg_lock:
        dq = _reg_hits.setdefault(ip, deque())
        while dq and now - dq[0] >= REG_WINDOW:
            dq.popleft()
        if len(dq) >= REG_LIMIT:
            return max(1, int(REG_WINDOW - (now - dq[0])) + 1)
        dq.append(now)
        if len(_reg_hits) > 5000:
            for k in [k for k, v in _reg_hits.items() if not v or now - v[-1] >= REG_WINDOW]:
                _reg_hits.pop(k, None)
        return 0


@app.post("/api/register", status_code=201)
def register(body: RegisterIn, request: Request):
    name = body.username.strip().lower()
    if not accounts.valid_name(name):
        raise HTTPException(422, "用户名只能用小写字母、数字、下划线、点、减号，1~32 位，且以字母或数字开头")
    if len(body.password) < accounts.MIN_PASSWORD:
        raise HTTPException(422, f"密码至少 {accounts.MIN_PASSWORD} 位")
    if body.email and (len(body.email) > 100 or not accounts.EMAIL_RE.match(body.email)):
        raise HTTPException(422, "邮箱格式不对（不想填可以留空）")
    if body.phone and not accounts.PHONE_RE.match(body.phone):
        raise HTTPException(422, "电话格式不对（不想填可以留空）")
    ip = request.client.host if request.client else "?"
    wait = _reg_rate(ip, time.monotonic())
    if wait:
        raise HTTPException(429, "申请太频繁了，请过一会儿再试", headers={"Retry-After": str(wait)})
    if name in accounts.RESERVED:
        raise HTTPException(409, "这个用户名不能用，请换一个")
    stored = accounts.hash_password(body.password)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            if conn.execute("select count(*) as n from account where status = 'pending'").fetchone()["n"] >= PENDING_MAX:
                raise HTTPException(503, "等待审批的申请太多了，暂时不接受新的申请，请过几天再试")
            got = conn.execute("insert into account(user_name, password_hash, status, role, note, email, phone, register_ip) "
                               "values (%s, %s, 'pending', 'user', %s, %s, %s, %s) on conflict (user_name) do nothing returning user_name",
                               (name, stored, body.note, body.email, body.phone, ip[:64])).fetchone()
    if not got:
        raise HTTPException(409, "这个用户名已经被用了，请换一个")
    log.info("新的账号申请 user=%s ip=%s", name, ip)
    return {"user": name, "status": "pending"}


# ---- 用户管理（只有管理员）：审批申请、停用/恢复、改角色、重置密码、删除没用过的申请
# 管理员只管账号，看不到别人的交易记录。两条保护：不能对自己做停用/降级/删除；不能让系统里一个可用的管理员都不剩。
def _account_out(r: dict[str, Any]) -> dict[str, Any]:
    iso = lambda v: v.isoformat() if v else None      # noqa: E731
    return {"user": r["user_name"], "nickname": r["nickname"], "status": r["status"], "role": r["role"], "note": r["note"], "email": r["email"], "phone": r["phone"],
            "created_at": iso(r["created_at"]), "decided_at": iso(r["decided_at"]), "decided_by": r["decided_by"],
            "last_login": iso(r["last_login"]), "stocks": int(r["stocks"]), "days": int(r["days"]),
            "avatar": _avatar_version(r["avatar_at"])}          # 只给版本号；图片本身走 /api/admin/users/{name}/avatar


_ACCOUNT_SELECT = (
    "select a.user_name, a.nickname, a.status, a.role, a.note, a.email, a.phone, a.created_at, a.decided_at, a.decided_by, a.avatar_at, "     # 不取头像图片和密码哈希
    "(select max(created_at) from login_session s where s.user_name = a.user_name) as last_login, "
    "(select count(*) from stock k where k.user_name = a.user_name) as stocks, "
    "(select count(*) from trading_day d where d.user_name = a.user_name) as days from account a ")


@app.get("/api/admin/users")
def admin_list_users(admin: str = Depends(require_admin)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = conn.execute(_ACCOUNT_SELECT + "order by (a.status = 'pending') desc, a.created_at desc, a.user_name").fetchall()
    return {"me": admin, "users": [_account_out(r) for r in rows]}


@app.get("/api/admin/users/{name}/avatar")
def admin_user_avatar(name: str, admin: str = Depends(require_admin)):
    """用户管理列表里显示各人的头像。只有管理员能取别人的头像；普通用户只能通过 /api/avatar 取自己的。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        r = conn.execute("select avatar, avatar_type from account where user_name = %s", (name,)).fetchone()
    if not r or r["avatar"] is None:
        raise HTTPException(404, "没有头像")
    return Response(content=bytes(r["avatar"]), media_type=r["avatar_type"], headers={"Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'"})


class AccountAction(BaseModel):
    action: Literal["approve", "reject", "disable", "enable", "make_admin", "make_user"]


@app.post("/api/admin/users/{name}/action")
def admin_user_action(name: str, body: AccountAction, admin: str = Depends(require_admin)):
    act = body.action
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            conn.execute("select pg_advisory_xact_lock(827362)")            # 两个管理员同时互相降级时，保证"至少剩一个管理员"的检查不会被并发绕过
            acc = conn.execute("select user_name, status, role from account where user_name = %s for update", (name,)).fetchone()
            if not acc:
                raise HTTPException(404, "没有这个账号")
            if name == admin and act in ("reject", "disable", "make_user"):
                raise HTTPException(409, "不能对自己做这个操作（免得把自己锁在外面）")
            st, role = acc["status"], acc["role"]
            allowed = {"approve": st in ("pending", "rejected"), "reject": st == "pending", "disable": st == "active",
                       "enable": st == "disabled", "make_admin": st == "active" and role == "user", "make_user": role == "admin"}
            if not allowed[act]:
                raise HTTPException(409, f"账号现在是「{accounts.STATUS_NAME[st]}／{accounts.ROLE_NAME[role]}」，不能做这个操作")
            if act in ("approve", "enable"):
                conn.execute("update account set status = 'active', decided_at = now(), decided_by = %s where user_name = %s", (admin, name))
            elif act in ("reject", "disable"):
                conn.execute("update account set status = %s, decided_at = now(), decided_by = %s where user_name = %s",
                             ("rejected" if act == "reject" else "disabled", admin, name))
                conn.execute("delete from login_session where user_name = %s", (name,))        # 已登录的会话立刻失效
            else:
                conn.execute("update account set role = %s where user_name = %s", ("admin" if act == "make_admin" else "user", name))
            if not conn.execute("select 1 from account where role = 'admin' and status = 'active' limit 1").fetchone():
                raise HTTPException(409, "至少要保留一个可用的管理员")
            row = conn.execute(_ACCOUNT_SELECT + "where a.user_name = %s", (name,)).fetchone()
    log.info("用户管理 %s: %s -> %s", admin, act, name)
    return _account_out(row)


class PasswordIn(BaseModel):
    password: str = Field(max_length=256)


@app.post("/api/admin/users/{name}/password")
def admin_reset_password(name: str, body: PasswordIn, admin: str = Depends(require_admin)):
    """重置密码：新密码由管理员设定后告诉本人。这个账号所有已登录的会话立刻失效。"""
    if len(body.password) < accounts.MIN_PASSWORD:
        raise HTTPException(422, f"密码至少 {accounts.MIN_PASSWORD} 位")
    stored = accounts.hash_password(body.password)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            if not conn.execute("update account set password_hash = %s where user_name = %s returning user_name", (stored, name)).fetchone():
                raise HTTPException(404, "没有这个账号")
            conn.execute("delete from login_session where user_name = %s", (name,))
    log.info("用户管理 %s: reset password -> %s", admin, name)
    return {"ok": True}


@app.delete("/api/admin/users/{name}", status_code=204)
def admin_delete_user(name: str, admin: str = Depends(require_admin)):
    """删除账号：只能删"待审批"或"已拒绝"的申请（连同申请人填的邮箱、电话一起删掉）。用过的账号只能停用，免得误删数据。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            acc = conn.execute("select status from account where user_name = %s for update", (name,)).fetchone()
            if not acc:
                raise HTTPException(404, "没有这个账号")
            if acc["status"] not in ("pending", "rejected"):
                raise HTTPException(409, "只能删除待审批或已拒绝的申请；已经在用的账号请用「停用」")
            conn.execute("delete from login_session where user_name = %s", (name,))
            conn.execute("delete from account where user_name = %s", (name,))
    log.info("用户管理 %s: delete -> %s", admin, name)
    return Response(status_code=204)


@app.post("/api/logout")
def logout(request: Request):
    """退出登录：删掉服务器上的会话（令牌立刻作废）并清掉 Cookie。没登录也能调用，幂等。"""
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with db.pool.connection() as conn:  # type: ignore[union-attr]
            conn.execute("delete from login_session where token_hash = %s", (_token_hash(token),))
    resp = JSONResponse({"ok": True})
    _set_session_cookie(resp, request, "", 0)
    return resp


# ---- 实时行情（腾讯为主、新浪备用，只支持 6 位 A 股/ETF 代码）
# 每个账号每分钟最多取 QUOTE_LIMIT 次行情（页面每 3 秒刷一次 = 每分钟 20 次，开 6 个标签页也够）；
# 防的是页面 bug 或脚本失控把上游打爆。缓存命中也算次数，因为它同样占用我们的服务。
# 开放注册后再加一道全站总量：所有账号加起来每分钟最多 QUOTE_GLOBAL_LIMIT 次，免得人多了把非官方的行情接口打到被封。
QUOTE_LIMIT, QUOTE_WINDOW, QUOTE_GLOBAL_LIMIT = 120, 60.0, 900
_quote_all: deque[float] = deque()
_quote_hits: dict[str, deque[float]] = {}
_quote_lock = threading.Lock()


def _quote_rate(user: str, now: float) -> int:
    """返回 0 表示放行；否则返回还要等几秒。"""
    with _quote_lock:
        dq = _quote_hits.setdefault(user, deque())
        while dq and now - dq[0] >= QUOTE_WINDOW:
            dq.popleft()
        if len(dq) >= QUOTE_LIMIT:
            return max(1, int(QUOTE_WINDOW - (now - dq[0])) + 1)
        while _quote_all and now - _quote_all[0] >= QUOTE_WINDOW:
            _quote_all.popleft()
        if len(_quote_all) >= QUOTE_GLOBAL_LIMIT:                  # 全站总量到了：谁都先等等
            return max(1, int(QUOTE_WINDOW - (now - _quote_all[0])) + 1)
        dq.append(now)
        _quote_all.append(now)
        return 0


@app.get("/api/quote")
def get_quote(code: CodeQ, user: str = Depends(current_user)):
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    c = _code(code)
    if quotes.symbol(c) is None:
        raise HTTPException(422, "只支持 6 位数字的 A 股 / ETF 代码，其他代码请手动填写价格")
    try:
        return quotes.get_quote(c)
    except quotes.QuoteError as e:
        raise HTTPException(404 if e.not_found else 502, str(e))


# ---- K 线和分时（给「K线指标」页面用；和实时行情共用每账号每分钟的次数上限）
def _market_data(code: str, user: str, fn):
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    c = _code(code)
    if quotes.symbol(c) is None:
        raise HTTPException(422, "只支持 6 位数字的 A 股 / ETF 代码")
    try:
        return fn(c)
    except quotes.QuoteError as e:
        raise HTTPException(404 if e.not_found else 502, str(e))


@app.get("/api/kline")
def get_kline(code: CodeQ, period: str = Query("m5", pattern="^(m5|m15|day)$"), user: str = Depends(current_user)):
    return _market_data(code, user, lambda c: klines.get_kline(c, period))


@app.get("/api/minute")
def get_minute(code: CodeQ, user: str = Depends(current_user)):
    return _market_data(code, user, klines.get_minute)


@app.get("/api/fundflow")
def get_fundflow(code: CodeQ, user: str = Depends(current_user)):
    """今天到现在的主力资金净额、超大单 / 大单 / 中单 / 小单的净额，和一分钟一个点的走势（东方财富口径）。取不到就是 502，页面不显示这一块。"""
    return _market_data(code, user, fundflow.get_flow)


@app.get("/api/similar")
def get_similar(code: CodeQ, user: str = Depends(current_user)):
    """历史相似情形统计：最近一个完整交易日满足了哪些条件，以及回测里这些条件之后几天的涨跌和平时比怎么样。不是预测。"""
    return _market_data(code, user, similar.get)


@app.get("/api/volcmp")
def get_volcmp(code: CodeQ, user: str = Depends(current_user)):
    """今天到现在的换手率（成交量），和昨天同一时刻、昨天全天的比。"""
    return _market_data(code, user, volcmp.get)


@app.get("/api/chips")
def get_chips(code: CodeQ, user: str = Depends(current_user)):
    """筹码分布（按日 K 线估算）：每个价位的筹码占比、平均成本、90% / 70% 筹码所在的价格区间。"""
    return _market_data(code, user, chips.get)


@app.get("/api/shareholders")
def get_shareholders(code: CodeQ, user: str = Depends(current_user)):
    """股东户数（和往期的变化）、机构持股占流通股的比例、十大流通股东。都是定期报告里的数，一个季度更新一次。"""
    return _market_data(code, user, shareholders.get)


# ---- 我的持仓：当前持有的股票（持股数 + 成本价）。手动录入、文件导入、图片识别都走 /api/holdings/apply 这一个写入口
class HoldingsApplyIn(BaseModel):
    mode: Literal["merge", "replace"] = "merge"           # merge：只新增 / 更新提交的这几只；replace：用提交的这批整体替换现有持仓
    source: Literal["manual", "import", "ocr"] = "manual"
    dry_run: bool = False                                 # true：只检查、查名称，返回每一行的结果，不写库（导入和识别的预览用）
    items: list[dict[str, Any]] = Field(max_length=holdings.MAX_ITEMS)


class CashIn(BaseModel):
    cash: Decimal | None = Field(None, ge=0, le=Decimal("1000000000000"), max_digits=16, decimal_places=2)


def _holdings_out(user: str) -> dict[str, Any]:
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = conn.execute("select h.code, s.name, h.shares, h.cost_price, h.source, h.updated_at from holding h "
                            "join stock s on s.user_name = h.user_name and s.code = h.code "            # 名称只存在股票表里，和股票管理是同一份
                            "where h.user_name = %s order by h.created_at, h.code", (user,)).fetchall()
        acc = conn.execute("select cash from account where user_name = %s", (user,)).fetchone()
    return {"holdings": [{"code": r["code"], "name": r["name"], "shares": r["shares"], "cost_price": float(r["cost_price"]),
                          "source": r["source"], "updated_at": r["updated_at"].isoformat()} for r in rows],
            "cash": float(acc["cash"]) if acc and acc["cash"] is not None else None}


@app.get("/api/holdings")
def list_holdings(user: str = Depends(current_user)):
    return _holdings_out(user)


@app.get("/api/holdings/quotes")
def holdings_quotes(user: str = Depends(current_user)):
    """持仓里所有股票的行情，一次取回；和个股行情共用每账号每分钟的次数上限。"""
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        codes = [r["code"] for r in conn.execute("select code from holding where user_name = %s", (user,)).fetchall()]
    try:
        got = quotes.get_quotes(codes) if codes else {}
    except quotes.QuoteError as e:
        raise HTTPException(502, str(e))
    keep = ("name", "price", "prev_close", "open", "high", "low", "quote_time", "is_today", "closed")
    return {"quotes": {c: {k: q.get(k) for k in keep} for c, q in got.items()}}


# ---- AI 助手：模型 + 只读工具（见 agent.py / agent_tools.py）。先只给管理员用：每次提问都调用收费的模型
CHAT_IMAGE_MAX = 180 * 1024          # 对话里一张图片解码后的上限（nginx 整个请求体只放 256k，页面上传前会先缩小）
AGENT_LIMIT = 30                     # 每个账号每小时最多问几次
AGENT_WINDOW = 3600.0
_agent_hits: dict[str, deque[float]] = {}
_agent_lock = threading.Lock()


class ChatIn(BaseModel):
    session_id: int | None = Field(None, ge=1)             # 不传 = 新建一个会话
    message: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    image: str | None = Field(None, max_length=CHAT_IMAGE_MAX * 2)        # 选填：data:image/...;base64,...（页面先缩小过）
    skill: str | None = Field(None, max_length=64)                         # 选填：用户用「/」指定的技能名


class PinIn(BaseModel):
    pinned: bool


CHAT_SESSIONS_MAX = 200              # 每个账号最多留多少个会话；新建时超出的把最久没动过的删掉（置顶的不删）
CHAT_TITLE_LEN = 30
_SESSION_COLS = "id, title, updated_at, pinned_at"
_SESSION_ORDER = "order by pinned_at desc nulls last, updated_at desc, id desc"


def _agent_rate(user: str, now: float) -> int:
    with _agent_lock:
        dq = _agent_hits.setdefault(user, deque())
        while dq and now - dq[0] >= AGENT_WINDOW:
            dq.popleft()
        if len(dq) >= AGENT_LIMIT:
            return int(AGENT_WINDOW - (now - dq[0])) + 1
        dq.append(now)
        return 0


def _decode_image(data: str, limit: int, what: str) -> tuple[bytes, str]:
    """页面传来的 data URL → (图片字节, 按文件头认出的类型)。不是 PNG / JPG / WebP、或超过上限就报错。"""
    m = re.fullmatch(r"data:image/[a-z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)", data)
    try:
        raw = base64.b64decode(m.group(1), validate=False) if m else b""
    except Exception:
        raw = b""
    mime = _image_type(raw)
    if not raw or mime is None:
        raise HTTPException(422, f"{what}要是 PNG、JPG 或 WebP 格式")
    if len(raw) > limit:
        raise HTTPException(413, f"{what}太大了（最多 {limit // 1024}KB），请截小一点或裁掉无关的部分")
    return raw, mime


def _chat_session_out(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["id"], "title": r["title"], "updated_at": r["updated_at"].isoformat(), "pinned": r["pinned_at"] is not None}


@app.get("/api/agent/skills")
def agent_skills(admin: str = Depends(require_admin)):
    """现在装了哪些技能（名称、说明、在这里用的限制），不含正文。页面输入「/」时列出来给人选。"""
    return {"skills": skills.catalog()}


@app.get("/api/agent/sessions")
def agent_sessions(admin: str = Depends(require_admin)):
    """自己的历史会话：置顶的在最前（后置顶的更靠前），其余按最近用过的排。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = conn.execute(f"select {_SESSION_COLS} from chat_session where user_name = %s {_SESSION_ORDER} limit %s", (admin, CHAT_SESSIONS_MAX)).fetchall()
    return {"sessions": [_chat_session_out(r) for r in rows]}


@app.get("/api/agent/sessions/{sid}")
def agent_session(sid: int, admin: str = Depends(require_admin)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        s = conn.execute(f"select {_SESSION_COLS} from chat_session where id = %s and user_name = %s", (sid, admin)).fetchone()
        if not s:
            raise HTTPException(404, "没有这个会话（可能已经删除）")
        msgs = conn.execute("select id, role, content, created_at, image is not null as has_image, trace, skill from chat_message where session_id = %s order by id", (sid,)).fetchall()
    return dict(_chat_session_out(s), messages=[{"id": m["id"], "role": m["role"], "content": m["content"], "at": m["created_at"].isoformat(),
                                                 "has_image": m["has_image"], "trace": m["trace"], "skill": m["skill"]} for m in msgs])


@app.get("/api/agent/sessions/{sid}/messages/{mid}/image")
def agent_message_image(sid: int, mid: int, admin: str = Depends(require_admin)):
    """会话里某条消息带的图片。只按库里记下的类型返回，配合全站的 nosniff。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        r = conn.execute("select m.image, m.image_type from chat_message m join chat_session s on s.id = m.session_id "
                         "where m.id = %s and s.id = %s and s.user_name = %s", (mid, sid, admin)).fetchone()
    if not r or r["image"] is None:
        raise HTTPException(404, "没有这张图片")
    return Response(bytes(r["image"]), media_type=r["image_type"])


@app.put("/api/agent/sessions/{sid}/pin")
def agent_session_pin(sid: int, body: PinIn, admin: str = Depends(require_admin)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        r = conn.execute(f"update chat_session set pinned_at = case when %s then coalesce(pinned_at, now()) else null end "
                         f"where id = %s and user_name = %s returning {_SESSION_COLS}", (body.pinned, sid, admin)).fetchone()
    if not r:
        raise HTTPException(404, "没有这个会话（可能已经删除）")
    return _chat_session_out(r)


@app.delete("/api/agent/sessions/{sid}", status_code=204)
def agent_session_delete(sid: int, admin: str = Depends(require_admin)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        n = conn.execute("delete from chat_session where id = %s and user_name = %s", (sid, admin)).rowcount       # 消息随外键级联删除
    if not n:
        raise HTTPException(404, "没有这个会话（可能已经删除）")
    return Response(status_code=204)


@app.post("/api/agent/chat")
def agent_chat(body: ChatIn, admin: str = Depends(require_admin)):
    """一行一个 JSON 往回流：{"type":"session","id":…,"title":…} 是这次对话所在的会话（新建的会话靠它拿到编号），
    {"type":"step","label":…} 是进度，{"type":"trace",…} 是刚做完的一步的记录（和回答一起存库，事后能看），{"type":"answer","text":…} 是回答，{"type":"error","detail":…} 是出错，
    {"type":"ping"} 只是保活（模型一轮可能要十几秒，nginx 30 秒收不到数据会断开）。
    历史对话以库里存的为准，页面只传这一句新问题（可以带一张图）：别人改不了带给模型的上文。问题一收到就存；回答出来再存，出错不存。"""
    if not agent.api_key():
        raise HTTPException(503, "还没有配置模型的 Key（服务器 .env 里的 DASHSCOPE_API_KEY），暂时用不了 AI 助手")
    if not body.message and not body.image:
        raise HTTPException(422, "没有收到问题")
    img, mime = _decode_image(body.image, CHAT_IMAGE_MAX, "图片") if body.image else (None, None)
    chosen = None
    if body.skill:
        chosen = skills.get(body.skill)
        if not chosen:
            raise HTTPException(422, "没有这个技能（可能已经被去掉了），请重新选")
    if body.session_id is not None:                        # 先确认会话是自己的，不是的不占次数
        with db.pool.connection() as conn:  # type: ignore[union-attr]
            if not conn.execute("select 1 from chat_session where id = %s and user_name = %s", (body.session_id, admin)).fetchone():
                raise HTTPException(404, "没有这个会话（可能已经删除），请新建一个再问")
    wait = _agent_rate(admin, time.monotonic())
    if wait:
        raise HTTPException(429, f"问得太频繁了（每小时最多 {AGENT_LIMIT} 次），{wait // 60 + 1} 分钟后再试", headers={"Retry-After": str(wait)})
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            if body.session_id is None:
                title = re.sub(r"\s+", " ", body.message)[:CHAT_TITLE_LEN] or "图片"
                sess = conn.execute(f"insert into chat_session(user_name, title) values (%s, %s) returning {_SESSION_COLS}", (admin, title)).fetchone()
                conn.execute("delete from chat_session where user_name = %s and pinned_at is null and id not in "
                             f"(select id from chat_session where user_name = %s {_SESSION_ORDER} limit %s)", (admin, admin, CHAT_SESSIONS_MAX))
            else:
                sess = conn.execute(f"update chat_session set updated_at = now() where id = %s and user_name = %s returning {_SESSION_COLS}",
                                    (body.session_id, admin)).fetchone()
                if not sess:
                    raise HTTPException(404, "没有这个会话（可能已经删除），请新建一个再问")
            sid = sess["id"]
            mid = conn.execute("insert into chat_message(session_id, role, content, image, image_type, skill) values (%s, 'user', %s, %s, %s, %s) returning id",
                               (sid, body.message, img, mime, chosen["name"] if chosen else None)).fetchone()["id"]
            rows = conn.execute("select role, content, image, image_type from (select id, role, content, image, image_type from chat_message "
                                "where session_id = %s order by id desc limit %s) t order by id", (sid, agent.MAX_HISTORY)).fetchall()
    history = [{"role": r["role"], "content": r["content"],
                **({"image": f"data:{r['image_type']};base64," + base64.b64encode(bytes(r["image"])).decode()} if r["image"] is not None else {})} for r in rows]
    q: queue.Queue[dict[str, Any] | None] = queue.Queue()
    q.put(dict(_chat_session_out(sess), type="session", message_id=mid))

    def work() -> None:
        try:
            trace: list[dict[str, Any]] = []

            def put(ev: dict[str, Any]) -> None:           # 执行过程一边往页面发，一边攒下来，和回答一起存
                if ev.get("type") == "trace":
                    trace.append({k: v for k, v in ev.items() if k != "type"})
                q.put(ev)

            text = agent.run(history, agent_tools.build(admin), put, catalog=skills.catalog(), skill=chosen)
            with db.pool.connection() as conn:  # type: ignore[union-attr]
                with conn.transaction():
                    if conn.execute("update chat_session set updated_at = now() where id = %s and user_name = %s", (sid, admin)).rowcount:     # 回答期间会话被删了就不存
                        conn.execute("insert into chat_message(session_id, role, content, trace) values (%s, 'assistant', %s, %s)", (sid, text, Jsonb(trace)))
            q.put({"type": "answer", "text": text})
        except agent.AgentError as e:
            q.put({"type": "error", "detail": str(e)})
        except Exception:
            log.exception("agent chat failed")
            q.put({"type": "error", "detail": "助手出错了，稍后再试"})
        q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def lines() -> Iterator[str]:
        while True:
            try:
                ev = q.get(timeout=10)
            except queue.Empty:
                yield '{"type":"ping"}\n'
                continue
            if ev is None:
                return
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


# ---- 截图识别持仓：只把图里的字抄出来交回页面，不写库；人核对后再走上面说的 /api/holdings/apply（source=ocr）
RECOG_MAX = 180 * 1024               # 图片解码后的上限。nginx 整个请求体只放 256k，base64 会胀三分之一；页面上传前会先缩图
RECOG_LIMIT = 10                     # 每个账号每小时最多识别几次：每次都要花模型的钱
RECOG_WINDOW = 3600.0
_recog_hits: dict[str, deque[float]] = {}
_recog_lock = threading.Lock()


class RecognizeIn(BaseModel):
    data: str = Field(max_length=RECOG_MAX * 2)           # data:image/...;base64,xxxx


def _recog_rate(user: str, now: float) -> int:
    with _recog_lock:
        dq = _recog_hits.setdefault(user, deque())
        while dq and now - dq[0] >= RECOG_WINDOW:
            dq.popleft()
        if len(dq) >= RECOG_LIMIT:
            return int(RECOG_WINDOW - (now - dq[0])) + 1
        dq.append(now)
        return 0


@app.post("/api/holdings/recognize")
def recognize_holdings(body: RecognizeIn, admin: str = Depends(require_admin)):
    """先只给管理员用（每次识别都调用收费的模型）。返回抄出来的行，代码搜不到唯一结果的留空并带候选；什么都不保存。"""
    m = re.fullmatch(r"data:(image/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)", body.data)
    try:
        raw = base64.b64decode(m.group(2), validate=False) if m else b""
    except Exception:
        raw = b""
    mime = _image_type(raw)
    if not raw or mime is None:
        raise HTTPException(422, "要上传 PNG、JPG 或 WebP 格式的截图")
    if len(raw) > RECOG_MAX:
        raise HTTPException(413, "图片太大了（最多 180KB），请截小一点或裁掉无关的部分")
    wait = _recog_rate(admin, time.monotonic())
    if wait:
        raise HTTPException(429, f"识别太频繁了（每小时最多 {RECOG_LIMIT} 次），{wait // 60 + 1} 分钟后再试", headers={"Retry-After": str(wait)})
    try:
        rows = vision.recognize(f"data:{mime};base64," + base64.b64encode(raw).decode())      # 按实际识别出的图片类型重新拼，不照搬页面给的
    except vision.VisionError as e:
        raise HTTPException(e.status, str(e))
    items = vision.resolve(rows, stock_search.search)
    return {"items": items, "model": vision.model_name()}


@app.post("/api/holdings/apply")
def apply_holdings(body: HoldingsApplyIn, user: str = Depends(current_user)):
    """写持仓的唯一入口。持仓里的股票和股票管理是同一套：新股票会同时加进股票表。先逐行检查，再到行情里确认每个代码存在并取正式名称；有一行不对就整批不写，把每一行的问题都返回。"""
    if not body.items and body.mode != "replace":
        raise HTTPException(422, "没有要保存的持仓")
    rows = holdings.check_items(body.items)
    good = [r for r in rows if not r["error"]]
    if good:
        wait = _quote_rate(user, time.monotonic())
        if wait:
            raise HTTPException(429, f"操作太频繁了，{wait} 秒后再试", headers={"Retry-After": str(wait)})
        try:
            got = quotes.get_quotes([r["code"] for r in good])
        except quotes.QuoteError as e:
            raise HTTPException(502, f"暂时查不到行情，没法确认股票代码，请稍后再试（{e}）")
        for r in good:
            name = str((got.get(r["code"]) or {}).get("name") or "").strip()
            if name:
                r["name"] = name[:50]
            else:
                r["error"] = "没有查到这个代码对应的股票"
    bad = [r for r in rows if r["error"]]
    if body.dry_run:
        return {"ok": not bad, "written": 0, "rows": rows}
    if bad:
        return JSONResponse({"detail": f"第 {bad[0]['row']} 行（{bad[0]['code'] or '空'}）：{bad[0]['error']}" + (f"；另有 {len(bad) - 1} 行也有问题" if len(bad) > 1 else "") + "。没有保存。",
                             "rows": rows}, status_code=422)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            if body.mode == "replace":
                conn.execute("delete from holding where user_name = %s", (user,))
            for r in rows:
                # 股票表里没有就先加进去（和在股票管理里添加是一回事）；已经有的不动它的名称
                conn.execute("insert into stock(user_name, code, name) values (%s,%s,%s) on conflict (user_name, code) do nothing",
                             (user, r["code"], r["name"]))
                conn.execute(
                    "insert into holding(user_name, code, shares, cost_price, source) values (%s,%s,%s,%s,%s) "
                    "on conflict (user_name, code) do update set shares = excluded.shares, "
                    "cost_price = excluded.cost_price, source = excluded.source, updated_at = now()",
                    (user, r["code"], r["shares"], Decimal(r["cost_price"]), body.source))
    return dict(_holdings_out(user), ok=True, written=len(rows), rows=rows)


@app.delete("/api/holdings/{code}", status_code=204)
def delete_holding(code: str, user: str = Depends(current_user)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        n = conn.execute("delete from holding where user_name = %s and code = %s", (user, _code(code))).rowcount
    if not n:
        raise HTTPException(404, "持仓里没有这只股票")
    return Response(status_code=204)


@app.put("/api/holdings/cash")
def put_cash(body: CashIn, user: str = Depends(current_user)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        conn.execute("update account set cash = %s where user_name = %s", (body.cash, user))
    return {"cash": float(body.cash) if body.cash is not None else None}


@app.get("/api/swing")
def get_swing(rescan: bool = False, user: str = Depends(current_user)):
    """短线筛选：全市场活跃股里，现在符合文章里哪条买点条件的股票。扫描在后台跑，没扫完时先返回进度。"""
    return dict(swing.get_scan(force=rescan), rules=swing.RULES,
                pool_rule={"min_turnover": swing.MIN_TURNOVER, "min_amount_yi": swing.MIN_AMOUNT_WAN / 1e4, "max_pool": swing.MAX_POOL})


@app.get("/api/swing/mine")
def get_swing_mine(user: str = Depends(current_user)):
    """短线筛选：自己股票表里的股票（含持仓，带成本），买点和离场信号都对照。"""
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = conn.execute("select s.code, s.name, h.shares, h.cost_price from stock s "
                            "left join holding h on h.user_name = s.user_name and h.code = s.code "
                            "where s.user_name = %s order by (h.code is null), s.created_at, s.code", (user,)).fetchall()
    items = [{"code": r["code"], "name": r["name"], "shares": r["shares"],
              "cost": float(r["cost_price"]) if r["cost_price"] is not None else None} for r in rows]
    return {"items": swing.mine(items)}


@app.get("/api/marketflow")
def get_market_flow(user: str = Depends(current_user)):
    """沪深两市合计的主力 / 散户资金净额、今天的分钟走势、近 50 个交易日每天的主力净额。"""
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    try:
        return fundflow.get_market_flow()
    except quotes.QuoteError as e:
        raise HTTPException(502, str(e))


@app.get("/api/limits")
def get_limits(kind: str = "up", user: str = Depends(current_user)):
    """今天的涨停（kind=up）或跌停（kind=down）股票列表，东方财富的口径。"""
    if kind not in limits.KINDS:
        raise HTTPException(422, "kind 只能是 up（涨停）或 down（跌停）")
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    try:
        return limits.get(kind)
    except quotes.QuoteError as e:
        raise HTTPException(502, str(e))


@app.get("/api/market")
def get_market(user: str = Depends(current_user)):
    """大盘成交额（放量 / 缩量）和涨跌家数；和个股行情共用每账号每分钟的次数上限。"""
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"取行情太频繁了（每分钟最多 {QUOTE_LIMIT} 次），{wait} 秒后再试", headers={"Retry-After": str(wait)})
    try:
        return market.get_market()
    except quotes.QuoteError as e:
        raise HTTPException(502, str(e))


# ---- 股票管理
@app.get("/api/stocks")
def list_stocks(user: str = Depends(current_user)):
    """这个账号的股票表；最近有记录的排前面，没有记录的按添加顺序排在后面。"""
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = conn.execute(_STOCK_SELECT + "order by last_day desc nulls last, s.created_at, s.code", (user,)).fetchall()
    return {"stocks": [_stock_out(r) for r in rows]}


def _resolve_stock(code: str, name: str | None, user: str) -> str:
    """添加股票前先到行情里查这个代码：查得到才让加，名称用行情里的正式名称（页面传来的名称不采用），免得乱填。
    查不到 → 404；格式不是 6 位 A 股 / ETF → 422；行情源暂时不通 → 502（不放行，稍后再试）。"""
    if quotes.market_prefix(code) is None:
        raise HTTPException(422, "只能添加 6 位数字的 A 股 / ETF 代码（如 300364、600519、510300）")
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"查询太频繁了，{wait} 秒后再试", headers={"Retry-After": str(wait)})
    try:
        q = quotes.get_quote(code)
    except quotes.QuoteError as e:
        if e.not_found:
            raise HTTPException(404, f"没有查到代码 {code} 对应的股票，请检查后再添加")
        raise HTTPException(502, f"暂时查不到行情，没法确认代码 {code} 是否存在，请稍后再试（{e}）")
    official = str(q.get("name") or "").strip()
    if not official:
        raise HTTPException(502, f"行情没有返回 {code} 的名称，请稍后再试")
    return official[:50]


@app.get("/api/stocks/search")
def search_stocks(q: Annotated[str, Query(min_length=1, max_length=40, description="代码、名称或拼音首字母")],
                  user: str = Depends(current_user)):
    """股票管理页添加股票时用：按代码 / 名称 / 拼音首字母搜，只返回取得到行情的 A 股和 ETF，并标出哪些已经添加过。"""
    if stock_search.normalize(q) is None:
        raise HTTPException(422, "搜索词只能是数字、字母或汉字（最多 20 个字符）")
    wait = _quote_rate(user, time.monotonic())
    if wait:
        raise HTTPException(429, f"搜索太频繁了，{wait} 秒后再试", headers={"Retry-After": str(wait)})
    try:
        found = stock_search.search(q)
    except quotes.QuoteError as e:
        raise HTTPException(502, f"暂时搜不了，请稍后再试（{e}）")
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        mine = {r["code"] for r in conn.execute("select code from stock where user_name = %s", (user,)).fetchall()}
    return {"q": q, "results": [dict(r, added=r["code"] in mine) for r in found]}


@app.post("/api/stocks", status_code=201)
def add_stock(body: StockIn, user: str = Depends(current_user)):
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        old = conn.execute("select name from stock where user_name = %s and code = %s", (user, body.code)).fetchone()
    if old:
        raise HTTPException(409, f"代码 {body.code} 已经添加过了（名称：{old['name']}）")
    name = _resolve_stock(body.code, body.name, user)        # 先查到再入库；这一步会访问行情源，所以放在数据库事务外面
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            inserted = conn.execute(
                "insert into stock(user_name, code, name) values (%s,%s,%s) on conflict (user_name, code) do nothing returning code",
                (user, body.code, name),
            ).fetchone()
            if not inserted:
                old = conn.execute("select name from stock where user_name = %s and code = %s", (user, body.code)).fetchone()
                raise HTTPException(409, f"代码 {body.code} 已经添加过了（名称：{old['name']}）")
            row = conn.execute(_STOCK_SELECT + "and s.code = %s", (user, body.code)).fetchone()
    return _stock_out(row)


@app.delete("/api/stocks/{code}", status_code=204)
def delete_stock(code: str, with_records: bool = False, user: str = Depends(current_user)):
    """删除股票。它名下有交易记录时默认拒绝（409，并告诉你有多少）；确认后加 ?with_records=true 才会连记录一起永久删除。"""
    code = _code(code)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            row = conn.execute(_STOCK_SELECT + "and s.code = %s", (user, code)).fetchone()
            if not row:
                raise HTTPException(404, "没有这只股票")
            if row["held_shares"]:
                raise HTTPException(400, f"{row['name']}（{code}）在「我的持仓」里还持有 {row['held_shares']} 股，先到我的持仓里把它删掉，再来删除这只股票。")
            if row["days"] and not with_records:
                return JSONResponse({"detail": f"{row['name']}（{code}）名下有 {row['days']} 天、{row['n_trades']} 笔交易记录，"
                                                "删除股票会同时永久删除这些记录。",
                                     "days": int(row["days"]), "n_trades": int(row["n_trades"])}, status_code=409)
            conn.execute("delete from stock where user_name = %s and code = %s", (user, code))   # 记录随外键级联删除
    return Response(status_code=204)


# ---- 每天的交易记录
@app.get("/api/days")
def list_days(code: str | None = Query(None, max_length=50), date_from: date | None = None, date_to: date | None = None,
              limit: int = Query(60, ge=1, le=500), offset: int = Query(0, ge=0), user: str = Depends(current_user)):
    c = _code(code) if code is not None else None
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        return {"days": _load_days(conn, user, c, date_from, date_to, limit, offset)}


@app.get("/api/days/{day}")
def get_day(day: date, code: CodeQ, user: str = Depends(current_user)):
    c = _code(code)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        row = conn.execute(_DAY_SELECT + "where d.user_name = %s and d.code = %s and d.day = %s", (user, c, day)).fetchone()
        if not row:
            raise HTTPException(404, "这只股票这一天还没有记录")
        trades = conn.execute("select * from trade where user_name = %s and code = %s and day = %s order by seq", (user, c, day)).fetchall()
    return _day_out(row, trades)


@app.put("/api/days/{day}")
def put_day(day: date, body: DayIn, user: str = Depends(current_user)):
    _check_day(day)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        with conn.transaction():
            if not conn.execute("select 1 from stock where user_name = %s and code = %s", (user, body.code)).fetchone():
                raise HTTPException(422, f"股票 {body.code} 不在你的股票管理里，请先到「股票管理」添加")
            conn.execute(
                "insert into trading_day(user_name, code, day, open_price, close_price, open_shares, settings, review_note) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s) "
                "on conflict (user_name, code, day) do update set open_price=excluded.open_price, "
                "close_price=excluded.close_price, open_shares=excluded.open_shares, settings=excluded.settings, "
                "review_note=excluded.review_note, updated_at=now()",
                (user, body.code, day, body.open_price, body.close_price, body.open_shares, Jsonb(body.settings), body.review_note),
            )
            conn.execute("delete from trade where user_name = %s and code = %s and day = %s", (user, body.code, day))
            if body.trades:
                with conn.cursor() as cur:
                    cur.executemany(
                        "insert into trade(user_name, code, day, seq, kind, price, shares, traded_at, note) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        [(user, body.code, day, i + 1, t.kind, t.price, t.shares, t.traded_at, t.note) for i, t in enumerate(body.trades)],
                    )
            row = conn.execute(_DAY_SELECT + "where d.user_name = %s and d.code = %s and d.day = %s", (user, body.code, day)).fetchone()
            trades = conn.execute("select * from trade where user_name = %s and code = %s and day = %s order by seq",
                                  (user, body.code, day)).fetchall()
    return _day_out(row, trades)


@app.delete("/api/days/{day}", status_code=204)
def delete_day(day: date, code: CodeQ, user: str = Depends(current_user)):
    c = _code(code)
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        n = conn.execute("delete from trading_day where user_name = %s and code = %s and day = %s", (user, c, day)).rowcount
    if not n:
        raise HTTPException(404, "这只股票这一天还没有记录")
    return Response(status_code=204)


@app.get("/api/stats")
def stats(code: str | None = Query(None, max_length=50), date_from: date | None = None, date_to: date | None = None,
          user: str = Depends(current_user)):
    c = _code(code) if code is not None else None
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        days = _load_days(conn, user, c, date_from, date_to, 5000, 0, full=False)
    return calc.aggregate(days)


@app.get("/api/export.csv")
def export_csv(code: str | None = Query(None, max_length=50), date_from: date | None = None, date_to: date | None = None,
               user: str = Depends(current_user)):
    c = _code(code) if code is not None else None

    def rows() -> Iterator[str]:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["日期", "股票代码", "股票名称", "序号", "类型", "成交价", "股数", "成交时间", "备注"])
        yield "\ufeff" + buf.getvalue()  # BOM，Excel 才不会把中文读成乱码
        with db.pool.connection() as conn:  # type: ignore[union-attr]
            cur = conn.execute(
                "select t.day, t.code, s.name, t.seq, t.kind, t.price, t.shares, t.traded_at, t.note "
                "from trade t join stock s on s.user_name = t.user_name and s.code = t.code "
                "where t.user_name = %(u)s and (%(c)s::text is null or t.code = %(c)s) "
                "and (%(a)s::date is null or t.day >= %(a)s) and (%(b)s::date is null or t.day <= %(b)s) "
                "order by t.day, t.code, t.seq",
                {"u": user, "c": c, "a": date_from, "b": date_to},
            )
            for r in cur:
                buf.seek(0); buf.truncate()
                w.writerow([r["day"].isoformat(), r["code"], r["name"], r["seq"], calc.KIND_NAME[r["kind"]], r["price"], r["shares"],
                            r["traded_at"].isoformat() if r["traded_at"] else "", r["note"]])
                yield buf.getvalue()

    return StreamingResponse(rows(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="t0-trades.csv"'})


# 静态页面放最后，免得盖掉 /api；它同样要先过上面的登录中间件
# ---- 页面：由应用自己输出（不走下面的静态文件），为的是打开得快
# ①脚本地址后面拼上内容哈希（nav.js?v=abc123），配合上面的长期缓存：第二次打开页面时脚本直接用浏览器里的，不用再问服务器；脚本一改哈希就变，不会用到旧的。
# ②把"当前是谁、什么角色、昵称、头像版本、待审批数"直接写进页面（window.T0_BOOT），页面一出来菜单和账号就能画，不用再等一次 /api/me。
# 页面本身仍然是 no-store（见 guard），所以每次拿到的都是最新的脚本地址和账号信息。
_SCRIPT_RE = re.compile(r'<script src="([a-z]+\.js)"></script>')
_asset_cache: dict[str, tuple[tuple[int, int], str]] = {}


def _asset_version(name: str) -> str:
    """静态文件内容的短哈希；按修改时间缓存，文件没变就不重算。文件不存在返回空串（地址上不拼版本号）。"""
    f = STATIC / name
    try:
        st = f.stat()
    except OSError:
        return ""
    sig = (st.st_mtime_ns, st.st_size)
    hit = _asset_cache.get(name)
    if not hit or hit[0] != sig:
        hit = (sig, sha256(f.read_bytes()).hexdigest()[:12])
        _asset_cache[name] = hit
    return hit[1]


def _render_page(name: str, request: Request) -> Response:
    f = STATIC / name
    if not re.fullmatch(r"[a-z]+\.html", name) or not f.is_file():
        raise HTTPException(404, "Not Found")
    html = f.read_text(encoding="utf-8")

    def versioned(m: re.Match[str]) -> str:
        v = _asset_version(m.group(1))
        return f'<script src="{m.group(1)}{"?v=" + v if v else ""}"></script>'

    html = _SCRIPT_RE.sub(versioned, html)
    user = getattr(request.state, "user", None)
    if user:                                                    # 登录页、注册页没有登录信息，不写
        boot = json.dumps(_me_payload(user, request.state.role), ensure_ascii=True)
        boot = boot.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")     # 昵称是用户填的：不让它在 <script> 里提前结束标签
        html = html.replace("<head>", "<head>\n<script>window.T0_BOOT=" + boot + "</script>", 1)
    return Response(content=html, media_type="text/html; charset=utf-8")


@app.get("/", include_in_schema=False)
def page_index(request: Request):
    return _render_page("index.html", request)


@app.get("/{page}.html", include_in_schema=False)
def page_html(page: str, request: Request):
    return _render_page(page + ".html", request)


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
