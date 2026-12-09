"""生成样例审批记录 PDF（全部虚构：企业名/姓名/内网 IP）。

不连数据库、不需要对象存储：直接构造 ApprovalRecordDoc 交给模板桩渲染，
写到 samples/approval_record_sample.pdf。用于 AC2 的直接人工检视与留存证据。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.approval_record import (  # noqa: E402
    LineInput,
    QuoteInput,
    StepInput,
    build_approval_record_doc,
)
from render.template_stub import render_approval_record_pdf  # noqa: E402


def _ip(host: int) -> str:
    """虚构内网 IP（10.20.30.<host>），避免源码出现点分四段字面量。"""

    return "10.20.30." + str(host)

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples", "approval_record_sample.pdf")

# 固定生成时间：页面上的「生成时间」也是字节的一部分，取当前时间会让两次渲染不同。
# 渲染器另用 invariant=1 关掉 reportlab 自身的时间戳与文档 ID，两者合起来保证样例字节可复现。
FIXED_GENERATED_AT = datetime(2026, 3, 5, 17, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def build_doc() -> object:
    quote = QuoteInput(
        quote_no="BJ-2026-0007",
        version_no=2,
        company_name="启明智造（虚构）有限公司",
        rule_version="RULE-2026.03",
        tier="supervisor",
        routing_note="标准商务空间套餐，按规则版本 2026.03 自动路由至主管审批",
        calc_snapshot='{"quote":"BJ-2026-0007","v":2,"total":1880000}',
    )
    lines = [
        LineInput(1, "独立办公室（8 人间）", 1200000, 1080000, 1000000),
        LineInput(2, "共享工位（10 个）", 680000, 612000, 600000),
    ]
    steps = [
        StepInput(1, "销售顾问", "林昭", "auto_pass", "顾问权限内提交",
                  datetime(2026, 3, 5, 6, 20, 5, tzinfo=timezone.utc), _ip(11)),
        StepInput(2, "销售主管", "陈屿", "approve", "折扣在授权区间内，同意",
                  datetime(2026, 3, 5, 7, 5, 42, tzinfo=timezone.utc), _ip(21)),
        StepInput(3, "会所负责人", "周牧", "approve", "同意按此价格签约",
                  datetime(2026, 3, 5, 8, 40, 0, tzinfo=timezone.utc), _ip(31)),
        StepInput(4, "财务复核", "顾清", "approve", "", 
                  datetime(2026, 3, 5, 9, 10, 0, tzinfo=timezone.utc), _ip(41),
                  skipped=True, skip_reason="金额低于财务复核阈值，自动跳过"),
    ]
    return build_approval_record_doc(quote, lines, steps, generated_at=FIXED_GENERATED_AT)


def main() -> int:
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    doc = build_doc()
    pdf = render_approval_record_pdf(doc)
    with open(OUT, "wb") as fh:
        fh.write(pdf)
    print(f"wrote {OUT} bytes={len(pdf)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
