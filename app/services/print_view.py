"""
print_view.py - printable HTML of a generated Word or Excel report.

The browser cannot print a .docx / .xlsx directly, so the Print button opens
this page: headings, paragraphs, lists, tables (with their shading) and
pictures of the report, laid out for paper, and the browser's print dialog
opens by itself.

docx_to_html(data, title) / xlsx_to_html(data, title) -> str
"""
from __future__ import annotations

import base64
import datetime as dt
import html
import io

CSS = """
body { font-family: Arial, Helvetica, sans-serif; font-size: 10.5pt; color: #1f2a33; margin: 24px auto; max-width: 960px; }
h1 { font-size: 15pt; color: #1F3B63; margin: 18px 0 6px; } h2 { font-size: 12.5pt; margin: 14px 0 4px; } h3 { font-size: 11pt; margin: 10px 0 4px; }
.title { font-size: 20pt; font-weight: bold; margin: 0 0 4px; }
p { margin: 0 0 6px; line-height: 1.4; } ul, ol { margin: 0 0 6px 22px; padding: 0; } li { margin: 2px 0; }
table { border-collapse: collapse; margin: 6px 0 10px; width: 100%; page-break-inside: auto; }
td, th { border: 1px solid #c9d0d8; padding: 3px 6px; vertical-align: top; font-size: 9.5pt; }
tr { page-break-inside: avoid; }
img { max-width: 100%; height: auto; display: block; margin: 8px auto; page-break-inside: avoid; }
.sheet { page-break-before: always; } .sheet:first-of-type { page-break-before: auto; }
.sheet-name { font-size: 14pt; font-weight: bold; color: #1F3B63; border-bottom: 2px solid #7BAAF7; margin: 0 0 8px; padding-bottom: 2px; }
.note { color: #5d6975; font-style: italic; font-size: 9pt; }
.bar { position: sticky; top: 0; background: #f3f7ff; border: 1px solid #c9d8f6; padding: 8px 12px; border-radius: 6px; margin-bottom: 14px;
       display: flex; gap: 10px; align-items: center; font-size: 10pt; }
.bar button { font: inherit; padding: 4px 12px; cursor: pointer; }
@media print { .bar { display: none; } body { margin: 0; max-width: none; } }
"""


def _page(title: str, body: str) -> str:
    t = html.escape(title)
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{t}</title><style>{CSS}</style></head><body>"
            f"<div class='bar'><b>{t}</b><span style='margin-left:auto'></span>"
            f"<button onclick='window.print()'>Print</button><button onclick='window.close()'>Close</button></div>"
            f"{body}<script>window.addEventListener('load',function(){{setTimeout(function(){{window.print();}},500);}});</script>"
            f"</body></html>")


def _img(blob: bytes, ctype: str = "image/png") -> str:
    return f"<img src='data:{ctype};base64,{base64.b64encode(blob).decode('ascii')}'>"


# ------------------------------------------------------------------ Word
def docx_to_html(data: bytes, title: str) -> str:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(data))
    parts, list_open = [], None

    def close_list():
        nonlocal list_open
        if list_open:
            parts.append(f"</{list_open}>")
            list_open = None

    def runs_html(p) -> str:
        out = []
        for r in p.runs:
            t = html.escape(r.text).replace("\n", "<br>")
            if not t:
                continue
            if r.bold:
                t = f"<b>{t}</b>"
            if r.italic:
                t = f"<i>{t}</i>"
            out.append(t)
        return "".join(out) or html.escape(p.text)

    def images_of(el) -> list[str]:
        out = []
        for blip in el.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            part = doc.part.related_parts.get(rid) if rid else None
            if part is not None:
                out.append(_img(part.blob, getattr(part, "content_type", "image/png")))
        return out

    for el in doc.element.body.iterchildren():
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            imgs = images_of(el)
            style = (p.style.name if p.style is not None else "") or ""
            text = runs_html(p)
            is_list = el.find(qn("w:pPr") + "/" + qn("w:numPr")) is not None or style.startswith("List")
            if is_list and p.text.strip():
                kind = "ol" if "Number" in style else "ul"
                if list_open != kind:
                    close_list(); parts.append(f"<{kind}>"); list_open = kind
                parts.append(f"<li>{text}</li>")
                continue
            close_list()
            if imgs:
                parts.extend(imgs)
            if not p.text.strip():
                continue
            if style.startswith("Heading 1"):
                parts.append(f"<h1>{text}</h1>")
            elif style.startswith("Heading 2"):
                parts.append(f"<h2>{text}</h2>")
            elif style.startswith("Heading"):
                parts.append(f"<h3>{text}</h3>")
            elif style == "Title" or any((r.font.size and r.font.size.pt >= 18) for r in p.runs):
                parts.append(f"<div class='title'>{text}</div>")
            else:
                parts.append(f"<p>{text}</p>")
        elif el.tag == qn("w:tbl"):
            close_list()
            t = Table(el, doc)
            rows = []

            def _filled(c):
                shd = c._tc.find(qn("w:tcPr") + "/" + qn("w:shd"))
                f = shd.get(qn("w:fill")) if shd is not None else None
                return bool(f) and f not in ("auto", "FFFFFF")
            header = len(t.rows) > 1 and all(_filled(c) for c in t.rows[0].cells)
            for i, row in enumerate(t.rows):
                cells, seen = [], set()
                for c in row.cells:
                    if id(c._tc) in seen:           # merged cells repeat
                        continue
                    seen.add(id(c._tc))
                    shd = c._tc.find(qn("w:tcPr") + "/" + qn("w:shd"))
                    fill = shd.get(qn("w:fill")) if shd is not None else None
                    style = f" style='background:#{fill}'" if fill and fill not in ("auto", "FFFFFF") else ""
                    inner = "<br>".join(html.escape(pp.text) for pp in c.paragraphs if pp.text) or "&nbsp;"
                    inner += "".join(images_of(c._tc))
                    tag = "th" if i == 0 and header else "td"
                    cells.append(f"<{tag}{style}>{inner}</{tag}>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            parts.append("<table>" + "".join(rows) + "</table>")
    close_list()
    return _page(title, "".join(parts))


# ------------------------------------------------------------------ Excel
MAX_ROWS = 400        # per sheet; long data tabs are cut with a note


def _cell_text(c) -> str:
    v = c.value
    if v is None:
        return ""
    fmt = c.number_format or ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        if "%" in fmt:
            dec = fmt.split(".")[1].count("0") if "." in fmt else 0
            return f"{v * 100:.{dec}f}%"
        if isinstance(v, float):
            return f"{v:,.2f}" if abs(v) < 1e6 else f"{v:,.0f}"
        return f"{v:,}" if abs(v) >= 10000 else str(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime("%Y-%m-%d %H:%M") if isinstance(v, dt.datetime) else v.strftime("%Y-%m-%d")
    return str(v)


def xlsx_to_html(data: bytes, title: str) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data))
    parts = []
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        parts.append(f"<div class='sheet'><div class='sheet-name'>{html.escape(ws.title)}</div>")
        max_r = ws.max_row
        last = min(max_r, MAX_ROWS)
        rows = []
        for row in ws.iter_rows(min_row=1, max_row=last):
            cells = []
            for c in row:
                t = html.escape(_cell_text(c))
                style = ""
                try:
                    if c.fill is not None and c.fill.fill_type == "solid":
                        rgb = c.fill.fgColor.rgb
                        if isinstance(rgb, str) and len(rgb) >= 6 and rgb[-6:].upper() not in ("FFFFFF", "000000"):
                            style = f" style='background:#{rgb[-6:]}'"
                    if c.font is not None and c.font.b:
                        t = f"<b>{t}</b>" if t else t
                except (AttributeError, TypeError):
                    pass
                cells.append(f"<td{style}>{t}</td>")
            while cells and cells[-1] == "<td></td>":
                cells.pop()
            if cells:
                rows.append("<tr>" + "".join(cells) + "</tr>")
        if rows:
            width = max(r.count("<td") for r in rows)
            rows = [r.replace("</tr>", "<td></td>" * (width - r.count("<td")) + "</tr>") for r in rows]
            parts.append("<table>" + "".join(rows) + "</table>")
        if max_r > last:
            parts.append(f"<p class='note'>Showing the first {last:,} of {max_r:,} rows - open the Excel file for the rest.</p>")
        for im in getattr(ws, "_images", []):
            try:
                parts.append(_img(im._data()))
            except Exception:  # noqa: BLE001 - a picture that cannot be read is skipped
                pass
        parts.append("</div>")
    return _page(title, "".join(parts))


def to_html(data: bytes, filename: str) -> str:
    return xlsx_to_html(data, filename) if filename.lower().endswith(".xlsx") else docx_to_html(data, filename)
