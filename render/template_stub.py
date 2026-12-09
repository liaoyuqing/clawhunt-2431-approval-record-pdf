"""approval_record 模板服务的本地桩。

正式环境里「文书渲染服务」是独立服务，按 `approval_record` 模板把 `ApprovalRecordDoc`
渲染成 PDF。本单用一个可运行的本地桩 `render/template_stub.py` 实现同样的字段映射，
产出真实可抽全文的 PDF；换成正式渲染服务时只需要换适配层，`ApprovalRecordDoc` 结构不变。

字体：内嵌 reportlab 自带的 CID 字体 STSong-Light（无需任何外部字体文件），
保证 PDF 里中文可被 pdfplumber 完整抽取（AC2 依赖这一点）。
"""

from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from sales.approval_record import ApprovalRecordDoc, REP_TIER_NOTE

FONT_NAME = "STSong-Light"
_FONT_READY = False


def _ensure_font() -> None:
    global _FONT_READY
    if not _FONT_READY:
        pdfmetrics.registerFont(UnicodeCIDFont(FONT_NAME))
        _FONT_READY = True


def _styles():
    _ensure_font()
    ss = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=ss["Title"], fontName=FONT_NAME, fontSize=18, leading=24)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontName=FONT_NAME, fontSize=12, leading=18, spaceBefore=8)
    body = ParagraphStyle("b", parent=ss["BodyText"], fontName=FONT_NAME, fontSize=9.5, leading=15)
    cell = ParagraphStyle("c", parent=ss["BodyText"], fontName=FONT_NAME, fontSize=8.5, leading=12)
    return title, h2, body, cell


def _kv_table(rows, cell_style):
    data = [[Paragraph(k, cell_style), Paragraph(str(v), cell_style)] for k, v in rows]
    t = Table(data, colWidths=[42 * mm, 128 * mm])
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9ccd1")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f3f4f6")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def render_approval_record_pdf(doc: ApprovalRecordDoc) -> bytes:
    """把 `ApprovalRecordDoc` 渲染成 PDF 字节串。"""

    title_style, h2, body, cell = _styles()
    buf = io.BytesIO()
    # invariant=1：让 reportlab 不写入随当前时间变化的 /CreationDate、/ModDate 与文档 ID，
    # 同一 ApprovalRecordDoc 重复渲染得到逐字节相同的 PDF（AC2「样例字节可复现」依赖此点）。
    pdf = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="报价审批记录",
        author="会员空间平台",
        invariant=1,
    )
    story = []
    story.append(Paragraph(doc.title, title_style))
    if doc.tier_note:
        story.append(Paragraph(f"<b>{doc.tier_note}</b>", body))
    story.append(Spacer(1, 4 * mm))

    # 一、基本信息（字段顺序与 ApprovalRecordDoc 一致）
    story.append(Paragraph("一、基本信息", h2))
    story.append(_kv_table([
        ("报价编号", doc.quote_no),
        ("报价版本", f"第 {doc.quote_version} 版"),
        ("企业名", doc.company_name),
        ("规则版本", doc.rule_version),
        ("所需档位", f"{doc.tier_label}"),
        ("路由说明", doc.routing_note or "-"),
        ("整体让利率", doc.overall_discount_rate),
        ("calc_snapshot 的 SHA-256", doc.calc_snapshot_sha256),
    ], cell))

    # 二、报价明细
    story.append(Paragraph("二、报价明细", h2))
    head = [Paragraph(h, cell) for h in ("行号", "项目", "标准月租", "规则月租", "成交月租", "让利率")]
    rows = [head]
    for ln in doc.lines:
        rows.append([
            Paragraph(str(ln.line_no), cell),
            Paragraph(ln.item_name, cell),
            Paragraph(ln.standard_rent, cell),
            Paragraph(ln.rule_rent, cell),
            Paragraph(ln.deal_rent, cell),
            Paragraph(ln.discount_rate, cell),
        ])
    lt = Table(rows, colWidths=[12 * mm, 52 * mm, 26 * mm, 26 * mm, 26 * mm, 28 * mm])
    lt.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9ccd1")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eaed")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
    ]))
    story.append(lt)

    # 三、审批链：每一步是一个两列键值块（标签 | 值）。
    # 用两列块而不是多列表格：长"意见"只会在值列内折行，不会与时间/IP 列内容交错，
    # pdfplumber 抽取后去掉空白即可还原完整意见（AC2 长意见不截断依赖此布局）。
    story.append(Paragraph("三、审批链", h2))
    if doc.approval_steps:
        for st in doc.approval_steps:
            rows = [
                ["step", f"第 {st.step_no} 步"],
                ["角色", st.role_name],
                ["姓名", st.actor_name],
                ["动作", f"{st.action_label}（{st.action}）"],
                ["意见", st.comment],
                ["时间", st.acted_at],
                ["操作 IP", st.client_ip],
            ]
            data = []
            for idx, (k, v) in enumerate(rows):
                if k == "step":
                    data.append([Paragraph(f"<b>{v}</b>", cell), ""])
                else:
                    data.append([Paragraph(k, cell), Paragraph(str(v), cell)])
            t = Table(data, colWidths=[24 * mm, 146 * mm])
            t.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9ccd1")),
                ("SPAN", (0, 0), (1, 0)),
                ("BACKGROUND", (0, 0), (1, 0), colors.HexColor("#dfe3e8")),
                ("BACKGROUND", (0, 1), (0, -1), colors.HexColor("#f3f4f6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(t)
            story.append(Spacer(1, 2 * mm))
    else:
        story.append(Paragraph(doc.tier_note or "无审批步骤", body))

    # 四、被跳过的步骤
    story.append(Paragraph("四、被跳过的步骤", h2))
    if doc.skipped_steps:
        # 逐条展开：步骤、角色、姓名、跳过原因
        for st in doc.skipped_steps:
            story.append(Paragraph(
                f"第 {st.step_no} 步 · {st.role_name} · {st.actor_name}：跳过原因：{st.skip_reason}",
                body,
            ))
    else:
        story.append(Paragraph("无（审批链无被跳过的步骤）", body))

    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph(f"生成时间：{doc.generated_at}", body))

    pdf.build(story)
    return buf.getvalue()
