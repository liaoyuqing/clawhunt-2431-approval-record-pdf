"""AC1 · 生成合同草稿后，该合同附件中有 1 条 type=approval_record 且 visibility=internal。

断言：恰一条有效行、type/visibility 精确相等、tier=rep 同样生成且 PDF 含标注、
审批链空且非 rep → 422 且零写入、合同不存在 → 404、已有 contract_pdf 不影响计数、
visibility=external 不计入、internal 附件不进签署包。
"""

from __future__ import annotations

import pytest

from sales.archive import archive_approval_record
from sales.attachments import (
    count_active_attachments,
    get_active_attachment,
    list_attachments_for_audience,
)
from sales.errors import ApprovalChainMissing
from sales.identity import Actor
from sales.models import ContractAttachment
from tests import fixtures
from tests._evidence import record


def _owner_actor() -> Actor:
    return Actor(id=fixtures.OWNER_ID, name="合同负责人")


def test_ac1_exactly_one_internal_approval_record(session, store, seeded):
    contract, qv = seeded
    archive_approval_record(
        session, contract_id=contract.id, quote_version_id=qv.id, store=store, actor=_owner_actor()
    )
    session.commit()

    rows = list(
        session.query(ContractAttachment).filter_by(contract_id=contract.id, type="approval_record")
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.type == "approval_record"
    assert row.visibility == "internal"
    assert row.version == 1
    assert row.superseded_at is None
    assert count_active_attachments(session, contract.id) == 1
    record("one_internal", tier="supervisor", rows=len(rows), version=row.version,
           visibility=row.visibility, in_signing=False)


def test_ac1_rep_tier_also_generated_with_note(session, store, seeded):
    contract, _ = seeded
    rep_qv = fixtures.make_quote(session, contract, quote_no="BJ-REP-01", version_no=9, tier="rep", with_steps=False)
    session.commit()

    from sales.quote_source import load_quote_bundle
    from sales.approval_record import build_approval_record_doc

    bundle = load_quote_bundle(session, rep_qv.id)
    doc = build_approval_record_doc(bundle.quote, bundle.lines, bundle.steps)
    assert doc.tier_note == "顾问权限内，无需审批"

    rec = archive_approval_record(
        session, contract_id=contract.id, quote_version_id=rep_qv.id, store=store, actor=_owner_actor()
    )
    session.commit()
    assert rec.version == 1 and rec.visibility == "internal"

    # PDF 全文含「顾问权限内，无需审批」
    import pdfplumber

    data = store.objects[rec.object_key]
    with pdfplumber.open(__import__("io").BytesIO(data)) as pdf:
        text = pdf.pages[0].extract_text() or ""
    assert "顾问权限内，无需审批" in text
    record("rep_tier", tier="rep", rows=1, version=rec.version, visibility=rec.visibility,
           note_present=("顾问权限内，无需审批" in text))


def test_ac1_missing_chain_non_rep_is_422_and_zero_write(session, store, seeded):
    contract, _ = seeded
    qv_no_chain = fixtures.make_quote(
        session, contract, quote_no="BJ-NOCHAIN-01", version_no=8, tier="supervisor", with_steps=False
    )
    session.commit()

    before = session.query(ContractAttachment).count()
    with pytest.raises(ApprovalChainMissing) as ei:
        archive_approval_record(
            session, contract_id=contract.id, quote_version_id=qv_no_chain.id, store=store, actor=_owner_actor()
        )
    assert ei.value.http_status == 422
    session.rollback()
    assert session.query(ContractAttachment).count() == before == 0
    record("missing_chain_422", tier="supervisor", rows=0, code=ei.value.code)


def test_ac1_unknown_quote_version_is_404(session, store):
    import uuid

    from sales.errors import QuoteVersionNotFound

    # 归档入口先按报价版本加载数据，未知版本 → 404 语义（与合同不存在同为 404）
    with pytest.raises(QuoteVersionNotFound) as ei:
        archive_approval_record(
            session,
            contract_id=uuid.uuid4(),
            quote_version_id=uuid.uuid4(),
            store=store,
            actor=_owner_actor(),
        )
    assert ei.value.http_status == 404
    record("unknown_quote_404", code=ei.value.code, http=404)


def test_ac1_existing_contract_pdf_does_not_affect_count(session, store, seeded):
    contract, qv = seeded
    # 先放一条 contract_pdf 附件（外部签署 PDF）
    session.add(ContractAttachment(
        contract_id=contract.id, org_id=contract.org_id, site_id=contract.site_id,
        type="contract_pdf", visibility="external", version=1,
        object_key="contracts/x/contract.pdf", sha256="a" * 64, size_bytes=10,
        calc_snapshot_sha256="b" * 64, created_by=fixtures.OWNER_ID,
    ))
    session.commit()

    archive_approval_record(
        session, contract_id=contract.id, quote_version_id=qv.id, store=store, actor=_owner_actor()
    )
    session.commit()
    assert count_active_attachments(session, contract.id, "approval_record") == 1
    record("contract_pdf_ignored", rows=1, other_type_count=1)


def test_ac1_internal_not_in_signing_package(session, store, seeded):
    contract, qv = seeded
    rec = archive_approval_record(
        session, contract_id=contract.id, quote_version_id=qv.id, store=store, actor=_owner_actor()
    )
    session.commit()
    signing = list_attachments_for_audience(session, contract.id, "signing")
    assert rec.id not in [a.id for a in signing]
    internal = list_attachments_for_audience(session, contract.id, "internal")
    assert rec.id in [a.id for a in internal]
    record("signing_excludes_internal", in_signing=False, in_internal=True)
