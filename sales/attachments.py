"""合同附件：版本、替换、可见性白名单与下载前哈希复核。

三条硬规则的落点都在这个模块：

1. **同一合同同一 type 只允许一条有效附件**（AC1/AC3）：靠数据库部分唯一索引
   `UNIQUE (contract_id, type) WHERE superseded_at IS NULL` 兜底；应用层先 `SELECT ... FOR UPDATE`
   锁住合同行再算 `coalesce(max(version),0)+1`，避免并发两个事务都算成同一个 version。
2. **附件只追加不覆盖**：重新生成时旧行只写 `superseded_at`，不删除、不复用 object_key；
   新行 `version+1`。
3. **下载前重新校验哈希**（AC4）：签名预签名 URL 之前，把对象流式读回重算 SHA-256 与库内值比对，
   不一致抛 `AttachmentIntegrityFailed`（HTTP 500），并且不签 URL、写 `security_alert`。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import ensure_aware, utcnow
from .errors import (
    AttachmentIntegrityFailed,
    AttachmentNotFound,
    AttachmentObjectMissing,
    ContractNotFound,
)
from .identity import Actor, can_access_contract
from .models import Contract, ContractAttachment, SecurityAlert
from .storage import ObjectNotFound, ObjectStore, sha256_stream

ATTACHMENT_TYPE_APPROVAL = "approval_record"
VISIBILITY_INTERNAL = "internal"
VISIBILITY_EXTERNAL = "external"
PRESIGN_EXPIRES_SECONDS = 300


@dataclass(frozen=True)
class StoredAttachment:
    """一次生成/替换后返回的附件快照。"""

    id: uuid.UUID
    contract_id: uuid.UUID
    type: str
    visibility: str
    version: int
    object_key: str
    sha256: str
    size_bytes: int
    calc_snapshot_sha256: str
    superseded_at: datetime | None
    created: bool  # True=新建，False=幂等命中已有有效行


@dataclass(frozen=True)
class DownloadTicket:
    """下载接口返回。`url` 是 5 分钟有效的预签名链接。"""

    url: str
    expires_in: int


def _object_key(contract_id: uuid.UUID, attachment_id: uuid.UUID, version: int) -> str:
    """对象存储键：按合同/附件/版本分层，永不复用。"""

    return f"contracts/{contract_id}/attachments/{attachment_id}/v{version}.pdf"


def get_active_attachment(
    session: Session, contract_id: uuid.UUID, type: str = ATTACHMENT_TYPE_APPROVAL
) -> ContractAttachment | None:
    """取某合同某 type 当前有效（superseded_at IS NULL）的附件。"""

    return session.scalar(
        select(ContractAttachment)
        .where(
            ContractAttachment.contract_id == contract_id,
            ContractAttachment.type == type,
            ContractAttachment.superseded_at.is_(None),
            ContractAttachment.deleted_at.is_(None),
        )
        .order_by(ContractAttachment.version.desc())
        .limit(1)
    )


def list_active_attachments(
    session: Session, contract_id: uuid.UUID
) -> list[ContractAttachment]:
    """列某合同全部有效附件（供签署包/列表使用，不含已 superseded 的）。"""

    return list(
        session.scalars(
            select(ContractAttachment)
            .where(
                ContractAttachment.contract_id == contract_id,
                ContractAttachment.superseded_at.is_(None),
                ContractAttachment.deleted_at.is_(None),
            )
            .order_by(ContractAttachment.created_at)
        )
    )


def list_attachments_for_audience(
    session: Session, contract_id: uuid.UUID, audience: str
) -> list[ContractAttachment]:
    """按「受众」列附件（单一入口）。

    - `audience="signing"`：签署文件包，**只用白名单 visibility=external**，
      因此 `type=approval_record`、`visibility=internal` 的审批记录绝不会进签署包。
    - `audience="internal"`：内部视图，全部有效附件。
    """

    if audience == "signing":
        return list(
            session.scalars(
                select(ContractAttachment)
                .where(
                    ContractAttachment.contract_id == contract_id,
                    ContractAttachment.superseded_at.is_(None),
                    ContractAttachment.deleted_at.is_(None),
                    ContractAttachment.visibility == VISIBILITY_EXTERNAL,
                )
                .order_by(ContractAttachment.created_at)
            )
        )
    if audience == "internal":
        return list_active_attachments(session, contract_id)
    raise ValueError(f"未知受众: {audience}")


def _lock_contract(session: Session, contract_id: uuid.UUID) -> Contract:
    """锁住合同行（`SELECT ... FOR UPDATE`）。SQLite 下由 BEGIN IMMEDIATE 提供等价写锁。"""

    contract = session.scalar(
        select(Contract).where(Contract.id == contract_id).with_for_update()
    )
    if contract is None:
        raise ContractNotFound(f"合同不存在: {contract_id}")
    return contract


def upsert_approval_record_attachment(
    session: Session,
    *,
    contract_id: uuid.UUID,
    pdf_bytes: bytes,
    pdf_sha256: str,
    calc_snapshot_sha256: str,
    store: ObjectStore,
    actor: Actor,
    visibility: str = VISIBILITY_INTERNAL,
    type: str = ATTACHMENT_TYPE_APPROVAL,
) -> StoredAttachment:
    """生成/替换一条审批记录附件（在调用方事务内执行）。

    流程：锁合同行 → 找当前有效行；若 `calc_snapshot_sha256` 与此前历史某条一致则幂等返回
    已存在的那条（不新建）→ 否则写对象、把旧有效行置 `superseded_at`、插入 `version+1` 新行。
    """

    contract = _lock_contract(session, contract_id)

    # 幂等：若历史上（含当前有效与被 superseded 的）已有同 calc_snapshot 的附件，直接返回它。
    same_snapshot = session.scalar(
        select(ContractAttachment)
        .where(
            ContractAttachment.contract_id == contract_id,
            ContractAttachment.type == type,
            ContractAttachment.calc_snapshot_sha256 == calc_snapshot_sha256,
            ContractAttachment.deleted_at.is_(None),
        )
        .order_by(ContractAttachment.version.desc())
        .limit(1)
    )
    if same_snapshot is not None:
        return _to_stored(same_snapshot, created=False)

    current = get_active_attachment(session, contract_id, type)
    next_version = 1
    if current is not None:
        next_version = current.version + 1

    attachment_id = uuid.uuid4()
    object_key = _object_key(contract_id, attachment_id, next_version)
    stored = store.put_bytes(object_key, pdf_bytes)
    if stored.sha256 != pdf_sha256:
        # 写入前后哈希自检，防止存储层悄悄改写字节
        from .errors import ObjectStorageError

        raise ObjectStorageError("写入后对象哈希与预期不一致")

    now = utcnow()
    if current is not None:
        current.superseded_at = now
        session.add(current)
        session.flush()

    row = ContractAttachment(
        id=attachment_id,
        contract_id=contract_id,
        org_id=contract.org_id,
        site_id=contract.site_id,
        type=type,
        visibility=visibility,
        version=next_version,
        object_key=object_key,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        calc_snapshot_sha256=calc_snapshot_sha256,
        superseded_at=None,
        created_by=actor.id,
    )
    session.add(row)
    session.flush()
    return _to_stored(row, created=True)


def _to_stored(row: ContractAttachment, *, created: bool) -> StoredAttachment:
    return StoredAttachment(
        id=row.id,
        contract_id=row.contract_id,
        type=row.type,
        visibility=row.visibility,
        version=row.version,
        object_key=row.object_key,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
        calc_snapshot_sha256=row.calc_snapshot_sha256,
        superseded_at=ensure_aware(row.superseded_at),
        created=created,
    )


def _record_security_alert(
    session: Session,
    *,
    contract_id: uuid.UUID,
    attachment_id: uuid.UUID,
    alert_type: str,
    expected_sha256: str,
    actual_sha256: str,
    actor_id: str,
    client_ip: str,
    org_id: str,
    site_id: str,
    detail: str = "",
) -> SecurityAlert:
    alert = SecurityAlert(
        contract_id=contract_id,
        attachment_id=attachment_id,
        alert_type=alert_type,
        expected_sha256=expected_sha256,
        actual_sha256=actual_sha256,
        actor_id=actor_id,
        client_ip=client_ip,
        detail=detail,
        org_id=org_id,
        site_id=site_id,
        created_by=actor_id,
    )
    session.add(alert)
    session.flush()
    return alert


def resolve_download(
    session: Session,
    *,
    contract_id: uuid.UUID,
    attachment_id: uuid.UUID,
    actor: Actor,
    client_ip: str,
    store: ObjectStore,
) -> DownloadTicket:
    """下载接口的顺序化实现：鉴权 → 查附件 → 读对象重算哈希 → 比对 → 签 URL。

    - 鉴权失败：抛 AttachmentNotFound/CONTRACT_NOT_FOUND（对外 404），**不读对象**。
    - 哈希不一致：写 `security_alert`，抛 AttachmentIntegrityFailed（500），**不签 URL**。
    - 对象缺失：写告警，抛 AttachmentObjectMissing（502），**不签 URL**。
    - 全部通过：签 300 秒预签名 URL 返回。
    """

    contract = session.get(Contract, contract_id)
    if contract is None or contract.deleted_at is not None:
        raise ContractNotFound(f"合同不存在: {contract_id}")

    if not can_access_contract(contract, actor):
        # 无权限与不存在同一表现：404，且绝不读对象
        raise ContractNotFound("无权访问该合同或其附件")

    attachment = session.get(ContractAttachment, attachment_id)
    if (
        attachment is None
        or attachment.contract_id != contract_id
        or attachment.deleted_at is not None
    ):
        raise AttachmentNotFound(f"附件不存在: {attachment_id}")

    # —— 以下才开始读对象 ——
    try:
        stream = store.open_stream(attachment.object_key)
    except ObjectNotFound:
        _record_security_alert(
            session,
            contract_id=contract_id,
            attachment_id=attachment_id,
            alert_type="ATTACHMENT_OBJECT_MISSING",
            expected_sha256=attachment.sha256,
            actual_sha256="0" * 64,
            actor_id=actor.id,
            client_ip=client_ip,
            org_id=contract.org_id,
            site_id=contract.site_id,
            detail="对象存储中找不到附件对象",
        )
        session.commit()
        raise AttachmentObjectMissing(f"附件对象缺失: {attachment_id}")

    actual_sha256, actual_size = sha256_stream(stream)

    if actual_sha256 != attachment.sha256 or actual_size != attachment.size_bytes:
        _record_security_alert(
            session,
            contract_id=contract_id,
            attachment_id=attachment_id,
            alert_type="ATTACHMENT_INTEGRITY_FAILED",
            expected_sha256=attachment.sha256,
            actual_sha256=actual_sha256,
            actor_id=actor.id,
            client_ip=client_ip,
            org_id=contract.org_id,
            site_id=contract.site_id,
            detail=f"size_bytes expected={attachment.size_bytes} actual={actual_size}",
        )
        session.commit()
        raise AttachmentIntegrityFailed(
            "附件完整性校验失败：对象内容与归档哈希不一致"
        )

    # 校验通过后才签名
    url = store.presign_get(attachment.object_key, PRESIGN_EXPIRES_SECONDS)
    return DownloadTicket(url=url, expires_in=PRESIGN_EXPIRES_SECONDS)


def count_active_attachments(
    session: Session, contract_id: uuid.UUID, type: str = ATTACHMENT_TYPE_APPROVAL
) -> int:
    """有效附件计数（测试断言用）。"""

    return int(
        session.scalar(
            select(func.count())
            .select_from(ContractAttachment)
            .where(
                ContractAttachment.contract_id == contract_id,
                ContractAttachment.type == type,
                ContractAttachment.superseded_at.is_(None),
                ContractAttachment.deleted_at.is_(None),
            )
        )
        or 0
    )
