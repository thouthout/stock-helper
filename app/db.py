import logging
import os
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

log = logging.getLogger("t0journal.db")
MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"

pool: ConnectionPool | None = None


def open_pool(url: str | None = None) -> ConnectionPool:
    global pool
    url = url or os.environ["DATABASE_URL"]
    pool = ConnectionPool(url, min_size=1, max_size=5, kwargs={"row_factory": dict_row}, open=False)
    pool.open(wait=True, timeout=15)
    return pool


def close_pool() -> None:
    global pool
    if pool is not None:
        pool.close()
        pool = None


def migrate() -> None:
    """按文件名顺序执行还没跑过的 migrations/*.sql。advisory lock 防止多实例同时迁移。"""
    assert pool is not None
    with pool.connection() as conn:
        conn.execute("select pg_advisory_lock(827361)")
        try:
            conn.execute(
                "create table if not exists schema_migrations("
                "version text primary key, applied_at timestamptz not null default now())"
            )
            done = {r["version"] for r in conn.execute("select version from schema_migrations")}
            for f in sorted(MIGRATIONS.glob("*.sql")):
                if f.name in done:
                    continue
                log.info("applying migration %s", f.name)
                with conn.transaction():
                    conn.execute(f.read_text(encoding="utf-8"))
                    conn.execute("insert into schema_migrations(version) values (%s)", (f.name,))
        finally:
            conn.execute("select pg_advisory_unlock(827361)")
