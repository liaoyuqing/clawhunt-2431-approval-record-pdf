"""数据库引擎与会话工厂。

- PostgreSQL 16（工单统一栈）：真实行级锁，`SELECT ... FOR UPDATE` 生效，
  并发生成时第二个事务会阻塞在合同行锁上，直到第一个事务提交。
- SQLite（零依赖回退路径）：SQLite 没有行级锁，改用 `BEGIN IMMEDIATE` 在事务开始时
  取得写锁，把「锁住再算 version」的语义在两个后端上对齐。

连接串只从环境变量读取（`SALES_DATABASE_URL`），代码与仓库里不写死任何口令。
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

DEFAULT_SQLITE_PATH = "var/sales.db"


def utcnow() -> datetime:
    """带时区的当前 UTC 时间。"""

    return datetime.now(timezone.utc)


def ensure_aware(value: datetime | None) -> datetime | None:
    """把 SQLite 取回的 naive 时间补上 UTC 时区，保证跨后端语义一致。"""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def database_url() -> str:
    """当前生效的数据库连接串（来自环境变量，未设置时回退到本地 SQLite 文件）。"""

    url = os.environ.get("SALES_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if url:
        return url
    return "sqlite+pysqlite:///" + DEFAULT_SQLITE_PATH


def create_db_engine(url: str | None = None) -> Engine:
    """创建引擎；SQLite 走 `BEGIN IMMEDIATE` 写事务串行化。"""

    url = url or database_url()
    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _install_sqlite_immediate(engine)
        return engine
    return create_engine(url, future=True, pool_pre_ping=True)


def _install_sqlite_immediate(engine: Engine) -> None:
    """让 SQLite 的每个事务都以 `BEGIN IMMEDIATE` 开头，从而拿到写锁。"""

    @event.listens_for(engine, "connect")
    def _disable_implicit_begin(dbapi_connection, _record):  # pragma: no cover - 连接期钩子
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin_immediate(conn):  # pragma: no cover - 事务期钩子
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def make_session_factory(engine: Engine) -> sessionmaker:
    """会话工厂（`expire_on_commit=False`，提交后对象仍可读）。"""

    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def new_session(engine: Engine) -> Session:
    """新建一个会话（调用方负责提交/回滚）。"""

    return make_session_factory(engine)()
