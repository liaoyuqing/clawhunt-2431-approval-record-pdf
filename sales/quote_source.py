"""报价版本 / 审批链的读取口。

上游「报价版本、审批链、计算快照」由 S3-SALES / S2-CRM 提供。本单先用本仓的 mock 表
（`sales_quote_version` / `sales_quote_line` / `sales_approval_step`）承载这些数据，
读取后再转成 `approval_record` 的纯数据处理输入（`QuoteInput` / `LineInput` / `StepInput`）。

对接点：真实上线时把 `load_quote_bundle` 换成上游接口调用即可，
返回的仍是这几个 dataclass，归档逻辑不用改。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .approval_record import LineInput, QuoteInput, StepInput
from .db import ensure_aware
from .errors import QuoteVersionNotFound
from .models import ApprovalStep, QuoteLine, QuoteVersion


@dataclass(frozen=True)
class QuoteBundle:
    """报价版本的完整输入（供 approval_record 组装）。"""

    quote: QuoteInput
    lines: list[LineInput]
    steps: list[StepInput]


def _to_quote_input(qv: QuoteVersion) -> QuoteInput:
    return QuoteInput(
        quote_no=qv.quote_no,
        version_no=qv.version_no,
        company_name=qv.company_name,
        rule_version=qv.rule_version,
        tier=qv.tier,
        routing_note=qv.routing_note,
        calc_snapshot=qv.calc_snapshot,
    )


def _to_line_input(ql: QuoteLine) -> LineInput:
    return LineInput(
        line_no=ql.line_no,
        item_name=ql.item_name,
        standard_cents=ql.standard_rent_cents,
        rule_cents=ql.rule_rent_cents,
        deal_cents=ql.deal_rent_cents,
    )


def _to_step_input(st: ApprovalStep) -> StepInput:
    acted_at = ensure_aware(st.acted_at) or datetime.min
    return StepInput(
        step_no=st.step_no,
        role_name=st.role_name,
        actor_name=st.actor_name,
        action=st.action,
        comment=st.comment,
        acted_at=acted_at,
        client_ip=st.client_ip,
        skipped=st.skipped,
        skip_reason=st.skip_reason,
    )


def load_quote_bundle(session: Session, quote_version_id) -> QuoteBundle:
    """按报价版本 id 拉取报价、行、审批链。"""

    qv = session.get(QuoteVersion, quote_version_id)
    if qv is None:
        raise QuoteVersionNotFound(f"报价版本不存在: {quote_version_id}")

    lines = list(
        session.scalars(
            select(QuoteLine)
            .where(QuoteLine.quote_version_id == qv.id)
            .order_by(QuoteLine.line_no)
        )
    )
    steps = list(
        session.scalars(
            select(ApprovalStep)
            .where(ApprovalStep.quote_version_id == qv.id)
            .order_by(ApprovalStep.step_no)
        )
    )
    return QuoteBundle(
        quote=_to_quote_input(qv),
        lines=[_to_line_input(ql) for ql in lines],
        steps=[_to_step_input(st) for st in steps],
    )
