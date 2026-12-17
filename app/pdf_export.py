"""Official ReportLab PDF generator for Decision 2027 Cryptographic Audit Trail."""

from __future__ import annotations

import io
from collections import Counter
from datetime import timezone
from typing import Any, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.config import settings
from app.models import AuditLog, User, utcnow

# Decision 2027 Kenya Tricolor & Navy Palette
COLOR_NAVY = colors.HexColor("#0B1220")
COLOR_SLATE = colors.HexColor("#1E293B")
COLOR_GOLD = colors.HexColor("#D4AF37")
COLOR_RED = colors.HexColor("#BB0000")
COLOR_GREEN = colors.HexColor("#006600")
COLOR_MUTED = colors.HexColor("#475569")
COLOR_LIGHT_BG = colors.HexColor("#F8FAFC")
COLOR_BORDER = colors.HexColor("#CBD5E1")
COLOR_OK_BG = colors.HexColor("#ECFDF5")
COLOR_ERR_BG = colors.HexColor("#FEF2F2")


def _fmt_dt(dt: Any) -> str:
    if dt is None:
        return "-"
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def _safe(value: Any, max_len: int = 180) -> str:
    if value is None:
        return "-"
    text = str(value).strip()
    if len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return escape(text)


def _draw_page_chrome(canvas: Any, doc: Any) -> None:
    """Render official tricolor top ribbon and page footer on every page."""
    width, height = landscape(A4)
    canvas.saveState()

    # Kenya tricolor + gold header ribbon
    stripe_h = 2.2 * mm
    y_top = height - 8 * mm
    seg_w = (width - 28 * mm) / 4.0
    x0 = 14 * mm
    for idx, col in enumerate((COLOR_NAVY, COLOR_RED, COLOR_GREEN, COLOR_GOLD)):
        canvas.setFillColor(col)
        canvas.rect(x0 + idx * seg_w, y_top, seg_w, stripe_h, stroke=0, fill=1)

    # Footer
    canvas.setStrokeColor(COLOR_BORDER)
    canvas.setLineWidth(0.5)
    canvas.line(14 * mm, 12 * mm, width - 14 * mm, 12 * mm)
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(COLOR_MUTED)
    canvas.drawString(
        14 * mm,
        8 * mm,
        f"{settings.PROJECT_TITLE} — {settings.PROJECT_SUBTITLE} | Official Immutable Audit Trail (IEBC Election Date: {settings.ELECTION_DATE})",
    )
    canvas.drawRightString(width - 14 * mm, 8 * mm, f"Page {doc.page}")
    canvas.restoreState()


def generate_audit_trail_pdf(
    *,
    entries: list[AuditLog],
    chain_verification: dict[str, Any],
    generated_by: User,
    filters: Optional[dict[str, Any]] = None,
) -> bytes:
    """Render an official Decision 2027 Audit Trail PDF report and return raw PDF bytes."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=f"{settings.PROJECT_TITLE} — Audit Trail Report",
        author=f"{generated_by.full_name} ({generated_by.role.value})",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "D2027Title",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        textColor=COLOR_NAVY,
        spaceAfter=2,
    )
    subtitle_style = ParagraphStyle(
        "D2027Subtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        textColor=COLOR_MUTED,
        spaceAfter=8,
    )
    section_style = ParagraphStyle(
        "D2027Section",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=10.5,
        textColor=COLOR_NAVY,
        spaceBefore=8,
        spaceAfter=4,
    )
    cell_style = ParagraphStyle(
        "D2027Cell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.2,
        leading=9.2,
        textColor=COLOR_SLATE,
    )
    cell_mono = ParagraphStyle(
        "D2027CellMono",
        parent=cell_style,
        fontName="Courier",
        fontSize=6.8,
    )
    header_cell = ParagraphStyle(
        "D2027HeaderCell",
        parent=cell_style,
        fontName="Helvetica-Bold",
        fontSize=7.5,
        textColor=colors.white,
    )

    story: list[Any] = []

    # Header Title
    story.append(Paragraph(f"{_safe(settings.PROJECT_TITLE)} — {_safe(settings.PROJECT_SUBTITLE)}", title_style))
    story.append(
        Paragraph(
            f"Official Cryptographic Audit Trail Report &nbsp;|&nbsp; "
            f"Target Election Date: <b>{_safe(settings.ELECTION_DATE)}</b> &nbsp;|&nbsp; "
            f"Generated: <b>{_fmt_dt(utcnow())}</b>",
            subtitle_style,
        )
    )

    # Metadata + Integrity Verification Block
    chain_valid = bool(chain_verification.get("valid"))
    integrity_label = (
        "VERIFIED — SHA-256 HASH CHAIN INTACT"
        if chain_valid
        else f"INTEGRITY ALERT — CHAIN BROKEN AT ENTRY #{chain_verification.get('broken_at_id')}"
    )
    integrity_color = COLOR_GREEN if chain_valid else COLOR_RED
    integrity_bg = COLOR_OK_BG if chain_valid else COLOR_ERR_BG

    active_filters = {k: v for k, v in (filters or {}).items() if v is not None and str(v).strip() != ""}
    filters_text = (
        ", ".join(f"{_safe(k)}={_safe(v)}" for k, v in active_filters.items())
        if active_filters
        else "None (Full National Audit Scope)"
    )

    meta_data = [
        [
            Paragraph(f"<b>Exported By:</b> {_safe(generated_by.full_name)} ({_safe(generated_by.username)})", cell_style),
            Paragraph(f"<b>Designation:</b> {_safe(generated_by.role.value)}", cell_style),
            Paragraph(f"<b>Entries Included:</b> {len(entries)}", cell_style),
            Paragraph(f"<b>Total Chain Length:</b> {chain_verification.get('total_entries', len(entries))}", cell_style),
        ],
        [
            Paragraph(f"<b>Applied Filters:</b> {filters_text}", cell_style),
            Paragraph(
                f"<b>Latest Chain Hash:</b> <font name='Courier'>{_safe(str(chain_verification.get('latest_hash', ''))[:24])}...</font>",
                cell_style,
            ),
            Paragraph(f"<b>Chain Checked:</b> {_safe(chain_verification.get('checked_at', '-'))}", cell_style),
            Paragraph(
                f"<b>Integrity Status:</b> <font color='{integrity_color.hexval()}'><b>{integrity_label}</b></font>",
                cell_style,
            ),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[78 * mm, 64 * mm, 56 * mm, 71 * mm])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), COLOR_LIGHT_BG),
                ("BACKGROUND", (3, 1), (3, 1), integrity_bg),
                ("BOX", (0, 0), (-1, -1), 0.75, COLOR_BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, COLOR_BORDER),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 4 * mm))

    # Actor & Action Summary
    role_counts = Counter(e.actor_role for e in entries)
    action_counts = Counter(e.action for e in entries).most_common(6)
    story.append(Paragraph("Actor Designation & Top Action Summary", section_style))

    role_summary = " &nbsp;|&nbsp; ".join(
        f"<b>{_safe(role)}:</b> {role_counts.get(role, 0)}"
        for role in ("PA", "CPA1", "CPA2", "NCA", "SYSTEM")
    )
    action_summary = (
        " &nbsp;|&nbsp; ".join(f"<b>{_safe(act)}:</b> {cnt}" for act, cnt in action_counts)
        if action_counts
        else "No audit events recorded."
    )
    summary_table = Table(
        [
            [Paragraph(f"<b>By Role:</b> {role_summary}", cell_style)],
            [Paragraph(f"<b>Top Actions:</b> {action_summary}", cell_style)],
        ],
        colWidths=[269 * mm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.3, COLOR_BORDER),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(summary_table)
    story.append(Spacer(1, 3 * mm))
    story.append(HRFlowable(width="100%", thickness=0.6, color=COLOR_GOLD))
    story.append(Paragraph("Chronological Immutable Audit Entries", section_style))

    # Audit Log Table
    table_rows: list[list[Any]] = [
        [
            Paragraph("ID", header_cell),
            Paragraph("Timestamp (UTC)", header_cell),
            Paragraph("Actor (Role)", header_cell),
            Paragraph("Action", header_cell),
            Paragraph("Resource", header_cell),
            Paragraph("Station", header_cell),
            Paragraph("IP", header_cell),
            Paragraph("Details", header_cell),
            Paragraph("Entry SHA-256", header_cell),
        ]
    ]

    if not entries:
        table_rows.append(
            [
                Paragraph("-", cell_style),
                Paragraph("-", cell_style),
                Paragraph("-", cell_style),
                Paragraph("No matching audit entries found.", cell_style),
                Paragraph("-", cell_style),
                Paragraph("-", cell_style),
                Paragraph("-", cell_style),
                Paragraph("-", cell_style),
                Paragraph("-", cell_mono),
            ]
        )
    else:
        for entry in entries:
            res_label = f"{entry.resource_type}"
            if entry.resource_id:
                res_label = f"{res_label}#{entry.resource_id}"
            table_rows.append(
                [
                    Paragraph(str(entry.id), cell_mono),
                    Paragraph(_fmt_dt(entry.timestamp), cell_style),
                    Paragraph(f"<b>{_safe(entry.actor_username, 40)}</b><br/>[{_safe(entry.actor_role, 16)}]", cell_style),
                    Paragraph(f"<b>{_safe(entry.action, 48)}</b>", cell_style),
                    Paragraph(_safe(res_label, 42), cell_style),
                    Paragraph(_safe(entry.station_code or "-", 28), cell_mono),
                    Paragraph(_safe(entry.ip_address or "-", 24), cell_mono),
                    Paragraph(_safe(entry.details or "-", 140), cell_style),
                    Paragraph(_safe((entry.entry_hash or "")[:16], 18), cell_mono),
                ]
            )

    col_widths = [11 * mm, 33 * mm, 31 * mm, 33 * mm, 29 * mm, 26 * mm, 22 * mm, 58 * mm, 26 * mm]
    audit_table = Table(table_rows, colWidths=col_widths, repeatRows=1)
    audit_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), COLOR_NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, COLOR_LIGHT_BG]),
                ("BOX", (0, 0), (-1, -1), 0.6, COLOR_NAVY),
                ("INNERGRID", (0, 0), (-1, -1), 0.3, COLOR_BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
            ]
        )
    )
    story.append(audit_table)

    doc.build(story, onFirstPage=_draw_page_chrome, onLaterPages=_draw_page_chrome)
    return buffer.getvalue()
