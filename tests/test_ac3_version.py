"""AC3 · 重新生成后旧附件 superseded_at 非空，新附件 version 加 1。

覆盖：两次生成 → 2 行、旧 superseded 非空、新行 null、version 1→2、只 1 条有效；
三次 → version 到 3 且只 1 条有效；两次同 calc_snapshot → 幂等不新建；
渲染失败 → 旧行 superseded 保持 null、无新行；
并发（仅在 PG 上跑真行级锁）两连接同时生成不同快照 → 最终 2 行、version 1 与 2、有效 1 条。

每个用例用独立合同（自带版本号从 1 起），避免与其它夹具的报价版本号撞车。
"""

from __future__ import annotations

import threading

import pytest

from sales.archive import Renderer, archive_approval_record
from sales.attachments import count_active_attachments, get_active_attachment
from sales.db import new_session
from sales.identity import Actor
from sales.models import ContractAttachment
from tests import fixtures
from tests._evidence import record


def _actor() -> Actor:
    return Actor(id=fixtures.OWNER_ID)


def _fresh_contract(session, code):
    c = fixtures.make_contract(session, code=code)
    session.commit()
    return c


def test_ac3_regenerate_supersedes_and_bumps_version(session, store):
    contract = _fresh_contract(session, "HT-AC3-A")
    qv1 = fixtures.make_quote(session, contract, quote_no="BJ-A", version_no=1, calc_snapshot='{"v":1}')
    qv2 = fixtures.make_quote(session, contract, quote_no="BJ-A", version_no=2, calc_snapshot='{"v":2}')
    session.commit()

    r1 = archive_approval_record(session, contract_id=contract.id, quote_version_id=qv1.id, store=store, actor=_actor())
    session.commit()
    r2 = archive_approval_record(session, contract_id=contract.id, quote_version_id=qv2.id, store=store, actor=_actor())
    session.commit()

    rows = list(session.query(ContractAttachment).filter_by(contract_id=contract.id, type="approval_record").order_by(ContractAttachment.version))
    assert len(rows) == 2
    assert rows[0].version == 1 and rows[1].version == 2
    assert rows[0].superseded_at is not None
    assert rows[1].superseded_at is None
    assert count_active_attachments(session, contract.id) == 1
    assert r2.version == 2 and r2.created is True
    record("regenerate", runs=2, rows=len(rows), valid=1, versions="1,2",
           old_row_superseded=rows[0].superseded_at is not None, new_row_active=rows[1].superseded_at is None)


def test_ac3_third_generation_reaches_three(session, store):
    contract = _fresh_contract(session, "HT-AC3-B")
    for i in (1, 2, 3):
        qv = fixtures.make_quote(session, contract, quote_no="BJ-B", version_no=i, calc_snapshot=f'{{"v":{i}}}')
        session.commit()
        archive_approval_record(session, contract_id=contract.id, quote_version_id=qv.id, store=store, actor=_actor())
        session.commit()
    rows = list(session.query(ContractAttachment).filter_by(contract_id=contract.id, type="approval_record"))
    assert len(rows) == 3
    assert count_active_attachments(session, contract.id) == 1
    assert max(r.version for r in rows) == 3
    assert sum(1 for r in rows if r.superseded_at is None) == 1
    record("third_generation", runs=3, rows=3, valid=1, versions="1,2,3", superseded=2)


def test_ac3_same_snapshot_is_idempotent(session, store):
    contract = _fresh_contract(session, "HT-AC3-C")
    qv1 = fixtures.make_quote(session, contract, quote_no="BJ-C", version_no=1, calc_snapshot='{"same":true}')
    session.commit()
    r1 = archive_approval_record(session, contract_id=contract.id, quote_version_id=qv1.id, store=store, actor=_actor())
    session.commit()
    qv2 = fixtures.make_quote(session, contract, quote_no="BJ-C", version_no=2, calc_snapshot='{"same":true}')
    session.commit()
    r2 = archive_approval_record(session, contract_id=contract.id, quote_version_id=qv2.id, store=store, actor=_actor())
    session.commit()

    assert r2.id == r1.id
    assert r2.created is False
    assert count_active_attachments(session, contract.id) == 1
    assert session.query(ContractAttachment).filter_by(contract_id=contract.id).count() == 1
    record("idempotent_same_snapshot", runs=2, rows=1, created=False)


def test_ac3_render_failure_keeps_old_row_active(session, store):
    contract = _fresh_contract(session, "HT-AC3-D")
    qv1 = fixtures.make_quote(session, contract, quote_no="BJ-D", version_no=1, calc_snapshot='{"v":1}')
    session.commit()
    r1 = archive_approval_record(session, contract_id=contract.id, quote_version_id=qv1.id, store=store, actor=_actor())
    session.commit()

    class BoomRenderer(Renderer):
        def render(self, doc):
            raise RuntimeError("渲染服务不可用")

    qv2 = fixtures.make_quote(session, contract, quote_no="BJ-D", version_no=2, calc_snapshot='{"v":2}')
    session.commit()
    with pytest.raises(RuntimeError):
        archive_approval_record(session, contract_id=contract.id, quote_version_id=qv2.id, store=store, actor=_actor(), renderer=BoomRenderer())
    session.rollback()

    active = get_active_attachment(session, contract.id)
    assert active is not None and active.id == r1.id
    assert active.superseded_at is None
    assert session.query(ContractAttachment).filter_by(contract_id=contract.id).count() == 1
    record("render_failure_keeps_old", runs=2, rows=1, valid=1, old_row_superseded=False)


@pytest.mark.skipif(
    not (__import__("os").environ.get("SALES_TEST_PG_URL")),
    reason="并发行级锁用例需要 PostgreSQL；SQLite 无 FOR UPDATE，跳过",
)
def test_ac3_concurrent_different_snapshots_pg(engine, store):
    """两个连接同时为同一合同生成不同快照：最终 2 行、version 1 与 2、有效 1 条。"""

    s1 = new_session(engine)
    contract = fixtures.make_contract(s1, code="HT-AC3-CC")
    s1.commit()
    qv1 = fixtures.make_quote(s1, contract, quote_no="BJ-CC", version_no=1, calc_snapshot='{"c":1}')
    s1.commit()

    s2 = new_session(engine)
    qv2 = fixtures.make_quote(s2, contract, quote_no="BJ-CC", version_no=2, calc_snapshot='{"c":2}')
    s2.commit()

    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def run(session, qv):
        try:
            barrier.wait(timeout=10)
            archive_approval_record(session, contract_id=contract.id, quote_version_id=qv.id, store=store, actor=_actor())
            session.commit()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
            session.rollback()

    t1 = threading.Thread(target=run, args=(s1, qv1))
    t2 = threading.Thread(target=run, args=(s2, qv2))
    t1.start(); t2.start(); t1.join(timeout=30); t2.join(timeout=30)
    s1.close(); s2.close()

    check = new_session(engine)
    rows = list(check.query(ContractAttachment).filter_by(contract_id=contract.id, type="approval_record").order_by(ContractAttachment.version))
    assert errors == [], f"并发不应报错: {errors}"
    assert len(rows) == 2
    assert sorted(r.version for r in rows) == [1, 2]
    assert sum(1 for r in rows if r.superseded_at is None) == 1
    record("concurrent_two_conns", runs=2, rows=2, valid=1, versions="1,2", errors=len(errors))
    check.close()
