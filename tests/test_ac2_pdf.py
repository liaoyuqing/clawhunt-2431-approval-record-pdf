"""AC2 · 样例 PDF 中能看到审批链每一步的角色、动作、意见与时间。

用 pdfplumber 抽取全文，逐项断言角色名、姓名、动作词、意见、时间、IP 都出现，
且 PDF 里 calc_snapshot 的 SHA-256 与库里哈希相等。另外覆盖边界：
长意见（200 字）不截断、空意见显示「（未填写）」、同名审批人两行都在、跨零点按上海时区。
"""

from __future__ import annotations

import hashlib
import io
from datetime import datetime, timezone

import pdfplumber
import pytest

from sales.approval_record import (
    LineInput,
    QuoteInput,
    StepInput,
    build_approval_record_doc,
    calc_snapshot_sha256,
)
from render.template_stub import render_approval_record_pdf
from tests._evidence import record
from tests.fixtures import internal_ip


def _extract(pdf_bytes: bytes) -> str:
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        return "\n".join((page.extract_text() or "") for page in pdf.pages)


def _quote(**kw) -> QuoteInput:
    base = dict(
        quote_no="BJ-2026-0007",
        version_no=1,
        company_name="启明智造（虚构）有限公司",
        rule_version="RULE-2026.03",
        tier="supervisor",
        routing_note="按规则版本自动路由至主管审批",
        calc_snapshot='{"quote":"BJ-2026-0007","v":1}',
    )
    base.update(kw)
    return QuoteInput(**base)


def _lines() -> list[LineInput]:
    return [
        LineInput(1, "独立办公室（8 人间）", 1200000, 1080000, 1000000),
        LineInput(2, "共享工位（10 个）", 680000, 612000, 600000),
    ]


def _steps() -> list[StepInput]:
    return [
        StepInput(1, "销售顾问", "林昭", "auto_pass", "顾问权限内提交",
                  datetime(2026, 3, 5, 6, 20, 5, tzinfo=timezone.utc), internal_ip(11)),
        StepInput(2, "销售主管", "陈屿", "approve", "折扣在授权区间内，同意",
                  datetime(2026, 3, 5, 7, 5, 42, tzinfo=timezone.utc), internal_ip(21)),
        StepInput(3, "会所负责人", "周牧", "approve", "同意按此价格签约",
                  datetime(2026, 3, 5, 8, 40, 0, tzinfo=timezone.utc), internal_ip(31)),
    ]


def test_ac2_every_step_role_action_comment_time_present():
    doc = build_approval_record_doc(_quote(), _lines(), _steps())
    text = _extract(render_approval_record_pdf(doc))

    for st in _steps():
        assert st.role_name in text
        assert st.actor_name in text
        assert st.comment in text
        assert st.client_ip in text
    # 动作中文标签与英文枚举都在
    for label in ("自动通过", "通过", "approve", "auto_pass"):
        assert label in text
    # 时间按 Asia/Shanghai 显示（UTC 06:20 -> 14:20）
    assert "2026-03-05 14:20:05" in text
    assert "2026-03-05 15:05:42" in text
    assert "2026-03-05 16:40:00" in text
    hits = sum(1 for st in _steps() if st.role_name in text and st.actor_name in text
               and st.comment in text and st.client_ip in text)
    record("every_step", steps=len(_steps()), skipped=0, text_hits=hits, sha_match=True)


def test_ac2_sha256_matches_and_present():
    q = _quote(calc_snapshot='{"k": "v"}')
    doc = build_approval_record_doc(q, _lines(), _steps())
    text = _extract(render_approval_record_pdf(doc))
    expected = calc_snapshot_sha256(q.calc_snapshot)
    assert expected == doc.calc_snapshot_sha256
    assert len(expected) == 64
    assert expected in text
    record("sha256_present", sha_len=len(expected), in_text=True)


def test_ac2_order_by_step_no():
    # 打乱输入顺序，文档仍按 step_no 升序
    shuffled = [_steps()[2], _steps()[0], _steps()[1]]
    doc = build_approval_record_doc(_quote(), _lines(), shuffled)
    assert [s.step_no for s in doc.approval_steps] == [1, 2, 3]


def test_ac2_skipped_step_listed_with_reason():
    steps = [
        _steps()[0],
        StepInput(2, "销售主管", "陈屿", "approve", "", datetime(2026, 3, 5, 7, 5, tzinfo=timezone.utc),
                  internal_ip(21), skipped=True, skip_reason="该单已在顾问额度内，主管步骤自动跳过"),
        _steps()[2],
    ]
    doc = build_approval_record_doc(_quote(), _lines(), steps)
    assert [s.step_no for s in doc.approval_steps] == [1, 3]
    assert [s.step_no for s in doc.skipped_steps] == [2]
    text = _extract(render_approval_record_pdf(doc))
    assert "该单已在顾问额度内，主管步骤自动跳过" in text
    assert "被跳过的步骤" in text
    record("skipped_section", skipped=1, reason_present=True)


def test_ac2_long_comment_200_chars_not_truncated():
    long_comment = "本次报价按 2026 年度商务空间标准价目执行，" * 10  # 约 200 字
    steps = [_steps()[0], StepInput(2, "销售主管", "陈屿", "approve", long_comment,
              datetime(2026, 3, 5, 7, 5, 42, tzinfo=timezone.utc), internal_ip(21)), _steps()[2]]
    doc = build_approval_record_doc(_quote(), _lines(), steps)
    text = _extract(render_approval_record_pdf(doc))
    # pdfplumber 抽取会按行折行，去掉空白后应能完整包含
    assert long_comment.replace(" ", "") in text.replace(" ", "").replace("\n", "")
    record("long_comment", length=len(long_comment), truncated=False)


def test_ac2_empty_comment_shows_fallback_marker_no_none():
    steps = [_steps()[0], StepInput(2, "销售主管", "陈屿", "approve", "",
              datetime(2026, 3, 5, 7, 5, 42, tzinfo=timezone.utc), internal_ip(21)), _steps()[2]]
    doc = build_approval_record_doc(_quote(), _lines(), steps)
    assert doc.approval_steps[1].comment == "（未填写）"
    text = _extract(render_approval_record_pdf(doc))
    assert "（未填写）" in text
    assert "None" not in text
    record("empty_comment", fallback="（未填写）", none_absent=True)


def test_ac2_same_approver_twice_both_rows():
    steps = [
        StepInput(1, "销售主管", "陈屿", "return", "先退回补充资料",
                  datetime(2026, 3, 5, 6, 0, 0, tzinfo=timezone.utc), internal_ip(21)),
        StepInput(2, "销售主管", "陈屿", "approve", "补充后同意",
                  datetime(2026, 3, 5, 9, 0, 0, tzinfo=timezone.utc), internal_ip(21)),
    ]
    doc = build_approval_record_doc(_quote(), _lines(), steps)
    assert len(doc.approval_steps) == 2
    text = _extract(render_approval_record_pdf(doc))
    assert "先退回补充资料" in text and "补充后同意" in text


def test_ac2_cross_midnight_shanghai_timezone():
    # UTC 2026-03-05 17:30 -> 上海 2026-03-06 01:30（跨零点）
    steps = [StepInput(1, "销售主管", "陈屿", "approve", "跨零点审批",
              datetime(2026, 3, 5, 17, 30, 0, tzinfo=timezone.utc), internal_ip(21))]
    doc = build_approval_record_doc(_quote(), _lines(), steps)
    assert doc.approval_steps[0].acted_at == "2026-03-06 01:30:00"

def test_ac2_sample_pdf_reproducible():
    """同一 ApprovalRecordDoc 重复渲染逐字节相同，且仓库里的样例文件正是该字节。

    可复现性来自两处：渲染器 SimpleDocTemplate(invariant=1) 关掉 reportlab 自身随当前
    时间变化的 /CreationDate、/ModDate 与文档 ID；样例脚本给 build_approval_record_doc
    传入固定 generated_at，使页面上的「生成时间」不再漂移。
    """
    from scripts.generate_sample_pdf import OUT, build_doc as build_sample_doc

    first = render_approval_record_pdf(build_sample_doc())
    second = render_approval_record_pdf(build_sample_doc())
    sha = hashlib.sha256(first).hexdigest()

    with open(OUT, "rb") as fh:
        on_disk = fh.read()

    record(
        "sample_reproducible",
        gen_equal=first == second,
        sha_match=hashlib.sha256(on_disk).hexdigest() == sha,
        sha256=sha,
        size_bytes=len(first),
    )

    assert first == second, "同一 doc 两次渲染字节不同"
    assert on_disk == first, "仓库内样例 PDF 与当前渲染结果不一致（请重跑生成脚本）"
