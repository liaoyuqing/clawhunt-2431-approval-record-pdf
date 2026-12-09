"""归档编排：报价版本 → 审批记录 PDF → 合同附件（type=approval_record, visibility=internal）。

这一层把三件事串起来，但自己不写渲染细节与存储细节：

1. `approval_record.build_approval_record_doc` 组装文档；
2. 渲染服务（`render.template_stub` 本地桩）产出 PDF 字节；
3. `attachments.upsert_approval_record_attachment` 落库（含版本/替换/幂等）。

调用点：由报价生成合同草稿时、以及合同改由新版本报价重新生成时，调 `archive_approval_record`。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from . import approval_record
from .approval_record import ApprovalRecordDoc
from .attachments import StoredAttachment, upsert_approval_record_attachment
from .identity import Actor
from .quote_source import load_quote_bundle
from .storage import ObjectStore


@dataclass
class Renderer:
    """渲染器端口：把文档渲染成 PDF 字节。默认用本地桩，正式环境换远程渲染服务适配器。"""

    def render(self, doc: ApprovalRecordDoc) -> bytes:
        raise NotImplementedError


@dataclass
class StubRenderer(Renderer):
    """本地渲染桩：调用 `render.template_stub.render_approval_record_pdf`。"""

    def render(self, doc: ApprovalRecordDoc) -> bytes:
        from render.template_stub import render_approval_record_pdf

        return render_approval_record_pdf(doc)


def archive_approval_record(
    session: Session,
    *,
    contract_id: uuid.UUID,
    quote_version_id: uuid.UUID,
    store: ObjectStore,
    actor: Actor,
    renderer: Renderer | None = None,
    generated_at: datetime | None = None,
) -> StoredAttachment:
    """为一个报价版本生成并归档审批记录 PDF，返回附件快照。"""

    renderer = renderer or StubRenderer()
    bundle = load_quote_bundle(session, quote_version_id)

    # 非 rep 报价必须有审批链，否则 422 且零写入（在写对象与写库之前校验）。
    approval_record.validate_quote_has_approval_path(bundle.quote, bundle.steps)

    doc = approval_record.build_approval_record_doc(
        bundle.quote, bundle.lines, bundle.steps, generated_at=generated_at
    )
    pdf_bytes = renderer.render(doc)
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()

    return upsert_approval_record_attachment(
        session,
        contract_id=contract_id,
        pdf_bytes=pdf_bytes,
        pdf_sha256=pdf_sha256,
        calc_snapshot_sha256=doc.calc_snapshot_sha256,
        store=store,
        actor=actor,
    )
