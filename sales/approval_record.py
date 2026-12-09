"""报价审批记录的数据组装。

本模块**只做数据组装**：把「报价版本 + 报价行 + 审批链 + 计算快照」整理成字段顺序固定的
`ApprovalRecordDoc`，交给模板服务渲染。它不 import 任何存储客户端、不做 PDF 渲染、
不碰数据库会话——因此可以脱离数据库与对象存储单独做单元测试。

字段顺序固定（同一 quote 版本的同一 calc_snapshot 永远产出同一个 doc 结构），
这是「幂等」与「版本比较」的前提。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")

# 审批动作到中文标签的映射（PDF 里显示中文，库里存英文枚举）。
ACTION_LABELS = {
    "approve": "通过",
    "reject": "驳回",
    "return": "退回",
    "auto_pass": "自动通过",
}

# 档位到「所需档位说明」的映射；tier=rep 的报价不需要审批。
TIER_LABELS = {
    "rep": "顾问档（rep）",
    "supervisor": "主管档（supervisor）",
    "director": "总监档（director）",
    "venue_manager": "会所负责人档（venue_manager）",
}

REP_TIER_NOTE = "顾问权限内，无需审批"
MISSING_COMMENT = "（未填写）"


@dataclass(frozen=True)
class LineInput:
    """一条报价行的原始输入（金额单位：分）。"""

    line_no: int
    item_name: str
    standard_cents: int
    rule_cents: int
    deal_cents: int


@dataclass(frozen=True)
class StepInput:
    """一个审批步骤的原始输入。"""

    step_no: int
    role_name: str
    actor_name: str
    action: str
    comment: str
    acted_at: datetime
    client_ip: str = ""
    skipped: bool = False
    skip_reason: str = ""


@dataclass(frozen=True)
class QuoteInput:
    """报价版本（不含行与审批链）的原始输入。"""

    quote_no: str
    version_no: int
    company_name: str
    rule_version: str
    tier: str
    routing_note: str
    calc_snapshot: str


@dataclass(frozen=True)
class LineRecord:
    """渲染用的报价行（含逐行让利率）。"""

    line_no: int
    item_name: str
    standard_rent: str
    rule_rent: str
    deal_rent: str
    discount_rate: str


@dataclass(frozen=True)
class StepRecord:
    """渲染用的审批步骤（时间已转 Asia/Shanghai 字符串）。"""

    step_no: int
    role_name: str
    actor_name: str
    action: str
    action_label: str
    comment: str
    acted_at: str
    client_ip: str
    skip_reason: str


@dataclass(frozen=True)
class ApprovalRecordDoc:
    """审批记录文档（字段顺序固定）。

    顺序即 PDF 版式的顺序：报价编号/版本 → 企业名 → 规则版本 → 所需档位与路由 →
    整体让利率 → 每行三档月租与让利率 → 审批链每一步 → 被跳过步骤 → calc_snapshot 哈希 →
    生成时间。
    """

    schema_version: str
    title: str
    quote_no: str
    quote_version: int
    company_name: str
    rule_version: str
    required_tier: str
    tier_label: str
    tier_note: str
    routing_note: str
    overall_discount_rate: str
    lines: tuple[LineRecord, ...]
    approval_steps: tuple[StepRecord, ...]
    skipped_steps: tuple[StepRecord, ...]
    calc_snapshot_sha256: str
    generated_at: str


def _fmt_money(cents: int) -> str:
    """「分」转成可读的「元」字符串（保留 2 位）。"""

    yuan = cents / 100
    return f"{yuan:,.2f}"


def _fmt_rate(standard_cents: int, deal_cents: int) -> str:
    """让利率 = (标准 - 成交) / 标准，百分比保留 2 位；标准为 0 时返回 0.00%。"""

    if standard_cents <= 0:
        return "0.00%"
    rate = (standard_cents - deal_cents) / standard_cents * 100
    return f"{rate:.2f}%"


def _fmt_time(value: datetime) -> str:
    """UTC 时间转 Asia/Shanghai 显示（跨零点按上海时区落日期）。"""

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def calc_snapshot_sha256(calc_snapshot: str) -> str:
    """计算 calc_snapshot 的 SHA-256（十六进制小写，64 位）。"""

    return hashlib.sha256(calc_snapshot.encode("utf-8")).hexdigest()


def is_within_rep_authority(tier: str) -> bool:
    """tier=rep（顾问权限内）的报价无需审批，但仍生成记录并加标注。"""

    return tier == "rep"


def _build_line(line: LineInput) -> LineRecord:
    return LineRecord(
        line_no=line.line_no,
        item_name=line.item_name,
        standard_rent=_fmt_money(line.standard_cents),
        rule_rent=_fmt_money(line.rule_cents),
        deal_rent=_fmt_money(line.deal_cents),
        discount_rate=_fmt_rate(line.standard_cents, line.deal_cents),
    )


def _build_step(step: StepInput) -> StepRecord:
    comment = step.comment.strip() if step.comment else ""
    return StepRecord(
        step_no=step.step_no,
        role_name=step.role_name,
        actor_name=step.actor_name,
        action=step.action,
        action_label=ACTION_LABELS.get(step.action, step.action),
        comment=comment or MISSING_COMMENT,
        acted_at=_fmt_time(step.acted_at),
        client_ip=step.client_ip or "-",
        skip_reason=(step.skip_reason.strip() or MISSING_COMMENT) if step.skipped else "",
    )


def build_approval_record_doc(
    quote: QuoteInput,
    lines: list[LineInput],
    steps: list[StepInput],
    *,
    generated_at: datetime | None = None,
) -> ApprovalRecordDoc:
    """组装审批记录文档。

    - 审批链按 step_no 升序；被跳过的步骤单独进 `skipped_steps`，不混在正常步骤里。
    - tier=rep 时 `tier_note` 写「顾问权限内，无需审批」。
    - 让利率由标准月租与成交月租现算，不接受外部传入。
    """

    ordered = sorted(steps, key=lambda s: s.step_no)
    normal_steps = [s for s in ordered if not s.skipped]
    skipped_steps = [s for s in ordered if s.skipped]

    total_standard = sum(line.standard_cents for line in lines)
    total_deal = sum(line.deal_cents for line in lines)

    tier = quote.tier
    tier_label = TIER_LABELS.get(tier, tier)
    tier_note = REP_TIER_NOTE if is_within_rep_authority(tier) else ""

    doc = ApprovalRecordDoc(
        schema_version="approval_record.v1",
        title="报价审批记录",
        quote_no=quote.quote_no,
        quote_version=quote.version_no,
        company_name=quote.company_name,
        rule_version=quote.rule_version,
        required_tier=tier,
        tier_label=tier_label,
        tier_note=tier_note,
        routing_note=quote.routing_note.strip(),
        overall_discount_rate=_fmt_rate(total_standard, total_deal),
        lines=tuple(_build_line(line) for line in sorted(lines, key=lambda x: x.line_no)),
        approval_steps=tuple(_build_step(s) for s in normal_steps),
        skipped_steps=tuple(_build_step(s) for s in skipped_steps),
        calc_snapshot_sha256=calc_snapshot_sha256(quote.calc_snapshot),
        generated_at=_fmt_time(generated_at or datetime.now(timezone.utc)),
    )
    return doc


def validate_quote_has_approval_path(quote: QuoteInput, steps: list[StepInput]) -> None:
    """非 rep 报价必须有审批链，否则拒绝生成（调用方据此抛 422，零写入）。"""

    if is_within_rep_authority(quote.tier):
        return
    if not steps:
        from .errors import ApprovalChainMissing

        raise ApprovalChainMissing(
            f"报价 {quote.quote_no} v{quote.version_no} 档位为 {quote.tier}，但缺少审批链"
        )
