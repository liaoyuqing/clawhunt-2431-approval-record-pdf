"""pytest 夹具。

默认在 SQLite 上跑（零依赖、可复现本地 EXIT=0）；
设置 `SALES_TEST_PG_URL` 后整套用例改为在 PostgreSQL 16 上跑（每个用例一个独立 schema，
互不干扰；并发用例需要真实行级锁，必须在 PG 上才有意义）。
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from sales.models import Base


def _pg_url() -> str | None:
    return os.environ.get("SALES_TEST_PG_URL") or None


@pytest.fixture(autouse=True)
def dev_actor_env(monkeypatch):
    """测试期统一开启 dev 身份桩（生产路径由 request.state.actor 注入，见 sales/api.py）。

    用 monkeypatch 设置，用例结束后自动恢复；需要验证「关闭 dev 桩」的用例可自行
    `monkeypatch.delenv("SALES_DEV_ACTOR")`。
    """

    monkeypatch.setenv("SALES_DEV_ACTOR", "1")
    yield


@pytest.fixture()
def engine():
    """每个用例一个干净的数据库：PG 用独立 schema，SQLite 用独立临时文件。"""

    pg = _pg_url()
    if pg:
        schema = "test_" + uuid.uuid4().hex[:12]
        admin = create_engine(pg, future=True)
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        eng = create_engine(
            pg,
            future=True,
            connect_args={"options": f'-csearch_path="{schema}"'},
        )
        Base.metadata.create_all(eng)
        try:
            yield eng
        finally:
            eng.dispose()
            with admin.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()
        return

    # SQLite 回退：独立临时文件，允许跨线程多连接（并发用例）
    db_path = os.path.join(os.path.dirname(__file__), f".tmp_{uuid.uuid4().hex}.db")
    url = "sqlite+pysqlite:///" + db_path.replace("\\", "/")
    eng = create_engine(
        url,
        future=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()
        try:
            os.remove(db_path)
        except OSError:
            pass


@pytest.fixture()
def session(engine):
    from sales.db import new_session

    s = new_session(engine)
    try:
        yield s
    finally:
        s.close()


@pytest.fixture()
def store():
    from sales.storage import MemoryObjectStore

    return MemoryObjectStore()


@pytest.fixture()
def seeded(session):
    """建合同 + 一份带 3 步审批链的报价，返回 (contract, quote_version)。"""

    from tests import fixtures

    contract = fixtures.make_contract(session)
    qv = fixtures.make_quote(session, contract)
    session.commit()
    return contract, qv
