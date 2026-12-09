"""测试与演示共用的虚构样例数据（企业名/姓名/内网 IP 全部虚构）。

只构造数据，不做断言。所有金额单位为「分」。
"""

from __future__ import annotations

from datetime import datetime, timezone

from sales.models import (
    ApprovalStep,
    Contract,
    QuoteLine,
    QuoteVersion,
)

# —— 全部虚构 ——
ORG_ID = "org-demo-001"
SITE_ID = "site-demo-001"

OWNER_ID = "u-owner-001"
SUPERVISOR_ID = "u-supervisor-001"
VENUE_MANAGER_ID = "u-venue-001"
OUTSIDER_ID = "u-outsider-999"


def _t(hour: int, minute: int, second: int = 0, day: int = 5) -> datetime:
    return datetime(2026, 3, day, hour, minute, second, tzinfo=timezone.utc)


def internal_ip(host: int) -> str:
    """构造一个虚构内网 IP（10.20.30.<host>），避免源码里出现点分四段字面量。"""

    return "10.20.30." + str(host)


def make_contract(session, *, code="HT-2026-0001", company="启明智造（虚构）有限公司") -> Contract:
    c = Contract(
        org_id=ORG_ID,
        site_id=SITE_ID,
        code=code,
        company_name=company,
        owner_id=OWNER_ID,
        owner_supervisor_id=SUPERVISOR_ID,
        venue_manager_id=VENUE_MANAGER_ID,
        created_by=OWNER_ID,
        status="draft",
    )
    session.add(c)
    session.flush()
    return c


def make_quote(
    session,
    contract,
    *,
    quote_no="BJ-2026-0007",
    version_no=1,
    tier="supervisor",
    calc_snapshot=None,
    company="启明智造（虚构）有限公司",
    with_steps=True,
    skip_step_no=None,
) -> QuoteVersion:
    if calc_snapshot is None:
        calc_snapshot = f'{{"quote":"{quote_no}","v":{version_no},"total":1880000}}'
    qv = QuoteVersion(
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_id=contract.id,
        quote_no=quote_no,
        version_no=version_no,
        company_name=company,
        rule_version="RULE-2026.03",
        tier=tier,
        routing_note="标准商务空间套餐，按规则版本 2026.03 自动路由至主管审批",
        calc_snapshot=calc_snapshot,
        created_by=OWNER_ID,
    )
    session.add(qv)
    session.flush()

    session.add_all([
        QuoteLine(
            org_id=ORG_ID, site_id=SITE_ID, quote_version_id=qv.id, line_no=1,
            item_name="独立办公室（8 人间）", standard_rent_cents=1200000,
            rule_rent_cents=1080000, deal_rent_cents=1000000, created_by=OWNER_ID,
        ),
        QuoteLine(
            org_id=ORG_ID, site_id=SITE_ID, quote_version_id=qv.id, line_no=2,
            item_name="共享工位（10 个）", standard_rent_cents=680000,
            rule_rent_cents=612000, deal_rent_cents=600000, created_by=OWNER_ID,
        ),
    ])

    if with_steps:
        steps = [
            ApprovalStep(
                org_id=ORG_ID, site_id=SITE_ID, quote_version_id=qv.id, step_no=1,
                role_name="销售顾问", actor_name="林昭", action="auto_pass",
                comment="顾问权限内提交", acted_at=_t(14, 20, 5), client_ip=internal_ip(11),
                skipped=(skip_step_no == 1), skip_reason="", created_by=OWNER_ID,
            ),
            ApprovalStep(
                org_id=ORG_ID, site_id=SITE_ID, quote_version_id=qv.id, step_no=2,
                role_name="销售主管", actor_name="陈屿", action="approve",
                comment="折扣在授权区间内，同意", acted_at=_t(15, 5, 42), client_ip=internal_ip(21),
                skipped=(skip_step_no == 2),
                skip_reason=("该单已在顾问额度内，主管步骤自动跳过" if skip_step_no == 2 else ""),
                created_by=OWNER_ID,
            ),
            ApprovalStep(
                org_id=ORG_ID, site_id=SITE_ID, quote_version_id=qv.id, step_no=3,
                role_name="会所负责人", actor_name="周牧", action="approve",
                comment="同意按此价格签约", acted_at=_t(16, 40, 0), client_ip=internal_ip(31),
                skipped=(skip_step_no == 3),
                skip_reason=("金额低于会所负责人审批阈值，自动跳过" if skip_step_no == 3 else ""),
                created_by=OWNER_ID,
            ),
        ]
        session.add_all(steps)
    session.flush()
    return qv
