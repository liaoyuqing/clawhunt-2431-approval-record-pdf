"""初始表结构：合同、报价版本、报价行、审批链、合同附件、安全告警。

Revision ID: 0001_init
Revises:
Create Date: 2026-12-09

复刻 sales/models.py 的结构；部分唯一索引
UNIQUE (contract_id, type) WHERE superseded_at IS NULL
同时给出 PostgreSQL 与 SQLite 的 where 子句，两个后端都能建。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from sales.models import GUID

revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None


def _ts_columns() -> list[sa.Column]:
    return [
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("site_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "sales_contract",
        sa.Column("id", GUID, primary_key=True),
        *_ts_columns(),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("company_name", sa.String(128), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("owner_supervisor_id", sa.String(64), nullable=False),
        sa.Column("venue_manager_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
    )
    op.create_index("ix_sales_contract_org_id", "sales_contract", ["org_id"])
    op.create_index("ix_sales_contract_site_id", "sales_contract", ["site_id"])

    op.create_table(
        "sales_quote_version",
        sa.Column("id", GUID, primary_key=True),
        *_ts_columns(),
        sa.Column("contract_id", GUID, sa.ForeignKey("sales_contract.id"), nullable=False),
        sa.Column("quote_no", sa.String(64), nullable=False),
        sa.Column("version_no", sa.Integer, nullable=False),
        sa.Column("company_name", sa.String(128), nullable=False),
        sa.Column("rule_version", sa.String(64), nullable=False),
        sa.Column("tier", sa.String(32), nullable=False),
        sa.Column("routing_note", sa.Text, nullable=False, server_default=""),
        sa.Column("calc_snapshot", sa.Text, nullable=False),
        sa.UniqueConstraint("contract_id", "version_no", name="uq_sales_quote_version"),
    )
    op.create_index("ix_sales_quote_version_contract_id", "sales_quote_version", ["contract_id"])
    op.create_index("ix_sales_quote_version_org_id", "sales_quote_version", ["org_id"])
    op.create_index("ix_sales_quote_version_site_id", "sales_quote_version", ["site_id"])

    op.create_table(
        "sales_quote_line",
        sa.Column("id", GUID, primary_key=True),
        *_ts_columns(),
        sa.Column("quote_version_id", GUID, sa.ForeignKey("sales_quote_version.id"), nullable=False),
        sa.Column("line_no", sa.Integer, nullable=False),
        sa.Column("item_name", sa.String(128), nullable=False),
        sa.Column("standard_rent_cents", sa.BigInteger, nullable=False),
        sa.Column("rule_rent_cents", sa.BigInteger, nullable=False),
        sa.Column("deal_rent_cents", sa.BigInteger, nullable=False),
        sa.UniqueConstraint("quote_version_id", "line_no", name="uq_sales_quote_line"),
    )
    op.create_index("ix_sales_quote_line_quote_version_id", "sales_quote_line", ["quote_version_id"])

    op.create_table(
        "sales_approval_step",
        sa.Column("id", GUID, primary_key=True),
        *_ts_columns(),
        sa.Column("quote_version_id", GUID, sa.ForeignKey("sales_quote_version.id"), nullable=False),
        sa.Column("step_no", sa.Integer, nullable=False),
        sa.Column("role_name", sa.String(64), nullable=False),
        sa.Column("actor_name", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("comment", sa.Text, nullable=False, server_default=""),
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("client_ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("skipped", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("skip_reason", sa.Text, nullable=False, server_default=""),
        sa.UniqueConstraint("quote_version_id", "step_no", name="uq_sales_approval_step"),
    )
    op.create_index("ix_sales_approval_step_quote_version_id", "sales_approval_step", ["quote_version_id"])

    op.create_table(
        "sales_contract_attachment",
        sa.Column("id", GUID, primary_key=True),
        *_ts_columns(),
        sa.Column("contract_id", GUID, sa.ForeignKey("sales_contract.id"), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("object_key", sa.String(255), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("calc_snapshot_sha256", sa.CHAR(64), nullable=False),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("type IN ('approval_record', 'contract_pdf', 'other')", name="ck_sales_attachment_type"),
        sa.CheckConstraint("visibility IN ('internal', 'external')", name="ck_sales_attachment_visibility"),
        sa.CheckConstraint("length(sha256) = 64 AND sha256 = lower(sha256)", name="ck_sales_attachment_sha256"),
        sa.CheckConstraint(
            "length(calc_snapshot_sha256) = 64 AND calc_snapshot_sha256 = lower(calc_snapshot_sha256)",
            name="ck_sales_attachment_snapshot_sha256",
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_sales_attachment_size"),
        sa.CheckConstraint("version >= 1", name="ck_sales_attachment_version"),
    )
    op.create_index("ix_sales_contract_attachment_contract_id", "sales_contract_attachment", ["contract_id"])
    op.create_index(
        "uq_sales_attachment_active",
        "sales_contract_attachment",
        ["contract_id", "type"],
        unique=True,
        postgresql_where=sa.text("superseded_at IS NULL"),
        sqlite_where=sa.text("superseded_at IS NULL"),
    )

    op.create_table(
        "sales_security_alert",
        sa.Column("id", GUID, primary_key=True),
        *_ts_columns(),
        sa.Column("contract_id", GUID, nullable=False),
        sa.Column("attachment_id", GUID, nullable=False),
        sa.Column("alert_type", sa.String(64), nullable=False),
        sa.Column("expected_sha256", sa.CHAR(64), nullable=False),
        sa.Column("actual_sha256", sa.CHAR(64), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("client_ip", sa.String(64), nullable=False),
        sa.Column("detail", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_sales_security_alert_contract_id", "sales_security_alert", ["contract_id"])
    op.create_index("ix_sales_security_alert_attachment_id", "sales_security_alert", ["attachment_id"])


def downgrade() -> None:
    op.drop_table("sales_security_alert")
    op.drop_table("sales_contract_attachment")
    op.drop_table("sales_approval_step")
    op.drop_table("sales_quote_line")
    op.drop_table("sales_quote_version")
    op.drop_table("sales_contract")
