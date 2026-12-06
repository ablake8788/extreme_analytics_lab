"""
stat_report_files.py - the "Generated report" (statistical, no AI) as Word and Excel files.

The report text is the same Markdown that /api/report shows on the page
(report_generator.generate_markdown_report): title, configuration, chart,
summary statistics, findings, recommendations. This module renders it as

  build_docx(markdown, chart_png)                          -> .docx bytes
  build_xlsx(markdown, chart_png, table, include_data)     -> .xlsx bytes
        sheets: Report (all sections + chart), Data (every reading, optional)

so the files look like the page and carry the same numbers.
"""
from __future__ import annotations

import io
import re

import pandas as pd
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

BLUE = RGBColor(0x2F, 0x6F, 0xED)
GRAPHITE = RGBColor(0x1F, 0x2A, 0x33)
MUTED = RGBColor(0x5D, 0x69, 0x75)
BLUE_HEX, LINE_HEX, HEAD_HEX = "2F6FED", "D5DBE1", "1F3B57"


# ------------------------------------------------------------------ markdown -> blocks
def parse_markdown(md: str) -> list[tuple]:
    """Blocks: ('title', t) ('subtitle', t) ('note', t) ('h2', t) ('table', [rows]) ('bullet', t)
    ('chart',) ('rule',) ('text', t). Only what generate_markdown_report writes."""
    blocks, table = [], None
    for raw in md.splitlines():
        line = raw.rstrip()
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
                continue                                   # |---|---|
            if table is None:
                table = []
                blocks.append(("table", table))
            table.append(cells)
            continue
        table = None
        s = line.strip()
        if not s:
            continue
        if s.startswith("# "):
            blocks.append(("title", s[2:].strip()))
        elif s.startswith("### "):
            blocks.append(("subtitle", s[4:].strip()))
        elif s.startswith("## "):
            blocks.append(("h2", s[3:].strip()))
        elif s == "---":
            blocks.append(("rule",))
        elif s.startswith("!["):
            blocks.append(("chart",))
        elif s.startswith("- "):
            blocks.append(("bullet", s[2:].strip()))
        elif s.startswith("*") and s.endswith("*") and len(s) > 2:
            blocks.append(("note", s.strip("*").strip()))
        else:
            blocks.append(("text", s))
    return blocks


_INLINE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`)")


def plain(text: str) -> str:
    """Markdown inline marks removed (for Excel cells)."""
    return re.sub(r"\*\*([^*]+)\*\*", r"\1", re.sub(r"`([^`]+)`", r"\1", text))


# ------------------------------------------------------------------ Word
def _add_inline(p, text, size=10.5, color=None, bold=False, italic=False):
    for part in _INLINE.split(text):
        if not part:
            continue
        b, t, mono = bold, part, False
        if part.startswith("**") and part.endswith("**"):
            b, t = True, part[2:-2]
        elif part.startswith("`") and part.endswith("`"):
            t, mono = part[1:-1], True
        r = p.add_run(t)
        r.bold, r.italic = b, italic
        r.font.size = Pt(size)
        if mono:
            r.font.name = "Consolas"
        if color is not None:
            r.font.color.rgb = color


def _shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


def _borders(table):
    tblPr = table._tbl.tblPr
    b = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single"); e.set(qn("w:sz"), "4"); e.set(qn("w:color"), LINE_HEX)
        b.append(e)
    tblPr.append(b)


def _rule(doc):
    p = doc.add_paragraph()
    pPr = p._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bot = OxmlElement("w:bottom")
    bot.set(qn("w:val"), "single"); bot.set(qn("w:sz"), "6"); bot.set(qn("w:space"), "1"); bot.set(qn("w:color"), LINE_HEX)
    bdr.append(bot); pPr.append(bdr)
    p.paragraph_format.space_after = Pt(4)


def build_docx(markdown: str, chart_png: bytes | None, heading: str = "") -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(0.9)
    sec.top_margin = sec.bottom_margin = Inches(0.8)
    st = doc.styles["Normal"]
    st.font.name = "Calibri"; st.font.size = Pt(10.5)
    st.paragraph_format.space_after = Pt(5)

    if heading:
        p = doc.add_paragraph()
        _add_inline(p, heading, size=10, color=BLUE, bold=True)
    for blk in parse_markdown(markdown):
        kind = blk[0]
        if kind == "title":
            p = doc.add_paragraph()
            _add_inline(p, blk[1], size=20, color=GRAPHITE, bold=True)
            p.paragraph_format.space_after = Pt(2)
        elif kind == "subtitle":
            p = doc.add_paragraph()
            _add_inline(p, blk[1], size=11, color=MUTED)
        elif kind == "note":
            p = doc.add_paragraph()
            _add_inline(p, blk[1], size=9.5, color=MUTED, italic=True)
        elif kind == "h2":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(10)
            _add_inline(p, blk[1], size=14, color=BLUE, bold=True)
        elif kind == "rule":
            _rule(doc)
        elif kind == "bullet":
            p = doc.add_paragraph(style="List Bullet")
            _add_inline(p, blk[1])
        elif kind == "chart":
            if chart_png:
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.add_run().add_picture(io.BytesIO(chart_png), width=Inches(6.7))
        elif kind == "table":
            rows = blk[1]
            ncol = max(len(r) for r in rows)
            t = doc.add_table(rows=len(rows), cols=ncol)
            _borders(t)
            for i, r in enumerate(rows):
                for j in range(ncol):
                    cell = t.cell(i, j)
                    cell.text = ""
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_after = Pt(1)
                    txt = r[j] if j < len(r) else ""
                    if i == 0:
                        _add_inline(p, txt, size=10, color=RGBColor(0xFF, 0xFF, 0xFF), bold=True)
                        _shade(cell, HEAD_HEX)
                    else:
                        _add_inline(p, txt, size=10, bold=(j == 0))
                        if i % 2 == 0:
                            _shade(cell, "F3F6FA")
            doc.add_paragraph().paragraph_format.space_after = Pt(2)
        else:
            p = doc.add_paragraph()
            _add_inline(p, blk[1])
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ Excel
def build_xlsx(markdown: str, chart_png: bytes | None, table: pd.DataFrame | None = None,
               include_data: bool = True, heading: str = "") -> bytes:
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 70
    thin = Side(style="thin", color=LINE_HEX)
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor=HEAD_HEX)
    alt_fill = PatternFill("solid", fgColor="F3F6FA")
    wrap = Alignment(wrap_text=True, vertical="top")
    r = 1
    if heading:
        ws.cell(r, 1, heading).font = Font(bold=True, color=BLUE_HEX, size=10)
        r += 1
    for blk in parse_markdown(markdown):
        kind = blk[0]
        if kind == "title":
            ws.cell(r, 1, plain(blk[1])).font = Font(bold=True, size=18, color="1F2A33")
            r += 1
        elif kind in ("subtitle", "note"):
            ws.cell(r, 1, plain(blk[1])).font = Font(italic=(kind == "note"), size=10, color="5D6975")
            r += 1
        elif kind == "h2":
            r += 1
            ws.cell(r, 1, plain(blk[1])).font = Font(bold=True, size=13, color=BLUE_HEX)
            r += 1
        elif kind == "rule":
            continue
        elif kind == "bullet":
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
            c = ws.cell(r, 1, "• " + plain(blk[1]))
            c.alignment = wrap
            ws.row_dimensions[r].height = max(15, 15 * (len(blk[1]) // 120 + 1))
            r += 1
        elif kind == "chart":
            if chart_png:
                img = XLImage(io.BytesIO(chart_png))
                scale = 900 / img.width
                img.width, img.height = int(img.width * scale), int(img.height * scale)
                ws.add_image(img, f"A{r}")
                r += int(img.height / 20) + 2
        elif kind == "table":
            for i, row in enumerate(blk[1]):
                for j, txt in enumerate(row[:2]):
                    val = plain(txt)
                    try:
                        num = float(val.replace(",", "")) if i and j == 1 and re.fullmatch(r"-?[\d,]+(\.\d+)?", val) else None
                    except ValueError:
                        num = None
                    c = ws.cell(r, j + 1, num if num is not None else val)
                    c.border, c.alignment = box, wrap
                    if i == 0:
                        c.font, c.fill = Font(bold=True, color="FFFFFF"), head_fill
                    elif i % 2 == 0:
                        c.fill = alt_fill
                    if i and j == 0:
                        c.font = Font(bold=True)
                r += 1
            r += 1
        else:
            ws.cell(r, 1, plain(blk[1])).alignment = wrap
            r += 1

    pending = _data_sheet(wb, table) if include_data and table is not None and len(table) else None
    buf = io.BytesIO()
    wb.save(buf)
    if pending is None:
        return buf.getvalue()
    from app.services.xlsx_fast import inject
    return inject(buf.getvalue(), [pending])


def _data_sheet(wb, table: pd.DataFrame):
    """Header and the first reading with openpyxl; the other readings are returned
    as FastRows and written by xlsx_fast.inject after saving (same cell formats)."""
    from openpyxl.styles import Font, PatternFill
    from app.services.xlsx_fast import FastRows, col_letter
    t = table.loc[:, ~table.columns.duplicated(keep="last")].copy()
    first = [c for c in ("Timestamp", "Value") if c in t.columns]
    t = t[first + [c for c in t.columns if c not in first]]
    ws = wb.create_sheet("Data")
    ws.append(list(t.columns))
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=HEAD_HEX)
    for rec in t.head(1).itertuples(index=False, name=None):
        row = []
        for v in rec:
            if isinstance(v, pd.Timestamp):
                v = None if pd.isna(v) else v.to_pydatetime().replace(tzinfo=None)
            elif isinstance(v, float) and v != v:
                v = None
            elif hasattr(v, "item"):
                v = v.item()
            row.append(v)
        ws.append(row)
    for idx, name in enumerate(t.columns, start=1):
        ws.column_dimensions[ws.cell(1, idx).column_letter].width = 20 if name == "Timestamp" else max(10, min(28, len(str(name)) + 2))
        if name in ("Timestamp", "EventStartTime", "EventEndTime"):
            ws.cell(2, idx).number_format = "yyyy-mm-dd hh:mm:ss"
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{col_letter(len(t.columns))}{len(t) + 1}"
    return FastRows("Data", t.iloc[1:], first_row=3, style_row=2,
                    date_cols={c for c in t.columns if c in ("Timestamp", "EventStartTime", "EventEndTime")})
