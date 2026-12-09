"""SQLAlchemy 2 ORM 模型。

业务表统一含 id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at（软删除）；
金额一律以「分」存整数；sha256 固定 64 位小写十六进制列并带 CHECK 约束；
`visibility` 与 `type` 在库层用 CHECK 约束卡住。

关键约束（AC1/AC3）：

    UNIQUE (contract_id, type) WHERE superseded_at IS NULL

即「同一合同同一 type 只允许一条有效附件」。PostgreSQL 与 SQLite 都支持带 WHERE 的
部分唯一索引，因此两个后端用同一条 DDL 表达：并发插入时第二个事务直接被数据库拒绝，
不会出现两条有效行。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import CHAR, TypeDecorator


class GUID(TypeDecorator):
    """跨后端 UUID 类型。

    PostgreSQL 用原生 `uuid`；SQLite 用 32 位十六进制字符串存储。
    """

    impl = CHAR(32)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(32))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, uuid.UUID):
            value = uuid.UUID(str(value))
        if dialect.name == "postgresql":
            return value
        return value.hex

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


class Base(DeclarativeBase):
    """声明式基类。"""


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class TimestampMixin:
    """统一时间戳与软删除列。"""

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=_uuid)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Contract(TimestampMixin, Base):
    """合同。

    `owner_id` 是合同负责人，`owner_supervisor_id` 是其主管，`venue_manager_id` 是会所负责人；
    下载接口的可见范围只由这三个字段与访问者 id 决定。
    """

    __tablename__ = "sales_contract"

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    company_name: Mapped[str] = mapped_column(String(128), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_supervisor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    venue_manager_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")


class QuoteVersion(TimestampMixin, Base):
    """报价版本（上游 S3-SALES 提供的只读镜像）。"""

    __tablename__ = "sales_quote_version"

    contract_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("sales_contract.id"), nullable=False, index=True
    )
    quote_no: Mapped[str] = mapped_column(String(64), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    company_name: Mapped[str] = mapped_column(String(128), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(64), nullable=False)
    tier: Mapped[str] = mapped_column(String(32), nullable=False)
    routing_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    calc_snapshot: Mapped[str] = mapped_column(Text, nullable=False)

    lines: Mapped[list["QuoteLine"]] = relationship(
        back_populates="quote", cascade="all, delete-orphan", order_by="QuoteLine.line_no"
    )

    __table_args__ = (
        UniqueConstraint("contract_id", "version_no", name="uq_sales_quote_version"),
    )


class QuoteLine(TimestampMixin, Base):
    """报价行：标准月租 / 规则月租 / 成交月租，单位都是「分」。"""

    __tablename__ = "sales_quote_line"

    quote_version_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("sales_quote_version.id"), nullable=False, index=True
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_name: Mapped[str] = mapped_column(String(128), nullable=False)
    standard_rent_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rule_rent_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    deal_rent_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)

    quote: Mapped["QuoteVersion"] = relationship(back_populates="lines")

    __table_args__ = (
        UniqueConstraint("quote_version_id", "line_no", name="uq_sales_quote_line"),
    )


class ApprovalStep(TimestampMixin, Base):
    """审批链步骤。

    `action` 取 approve / reject / return / auto_pass；`skipped=True` 表示该步被跳过，
    跳过原因写在 `skip_reason`（PDF 里单列「已跳过步骤」一节）。
    """

    __tablename__ = "sales_approval_step"

    quote_version_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("sales_quote_version.id"), nullable=False, index=True
    )
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    role_name: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_name: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    acted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    client_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    skipped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    skip_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")

    __table_args__ = (
        UniqueConstraint("quote_version_id", "step_no", name="uq_sales_approval_step"),
    )


class ContractAttachment(TimestampMixin, Base):
    """合同附件。

    `type=approval_record` + `visibility=internal` 的这条就是「报价审批记录」归档。
    `version` 从 1 递增；重新生成时旧行写 `superseded_at`，新行 `version+1`。
    附件只追加不覆盖：不对旧行做 DELETE，也不复用 object_key。
    """

    __tablename__ = "sales_contract_attachment"

    contract_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("sales_contract.id"), nullable=False, index=True
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    calc_snapshot_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "type IN ('approval_record', 'contract_pdf', 'other')",
            name='ck_sales_attachment_type',
        ),
        CheckConstraint(
            "visibility IN ('internal', 'external')",
            name='ck_sales_attachment_visibility',
        ),
        CheckConstraint(
            "length(sha256) = 64 AND sha256 = lower(sha256)",
            name='ck_sales_attachment_sha256',
        ),
        CheckConstraint(
            "length(calc_snapshot_sha256) = 64 AND calc_snapshot_sha256 = lower(calc_snapshot_sha256)",
            name='ck_sales_attachment_snapshot_sha256',
        ),
        CheckConstraint("size_bytes >= 0", name="ck_sales_attachment_size"),
        CheckConstraint("version >= 1", name="ck_sales_attachment_version"),
        Index(
            "uq_sales_attachment_active",
            "contract_id",
            "type",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
            sqlite_where=text("superseded_at IS NULL"),
        ),
    )


class SecurityAlert(TimestampMixin, Base):
    """安全告警。下载时发现对象被篡改即写一条。"""

    __tablename__ = "sales_security_alert"

    contract_id: Mapped[uuid.UUID] = mapped_column(GUID, nullable=False, index=True)
    attachment_id: Mapped[uuid.UUID] = mapped_column(GUID, nullable=False, index=True)
    alert_type: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    actual_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    client_ip: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
