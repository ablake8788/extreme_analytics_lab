"""
xlsx_fast.py - write the large data sheets of the Excel reports quickly.

openpyxl builds every cell as a Python object and then writes it out again;
for a 60,000-reading results table (more than a million cells) that takes
10-15 seconds. The reports keep using openpyxl for their layout and for the
header and the FIRST data row of a data sheet. The remaining rows are written
here straight into the sheet's XML, column by column, reusing the cell styles
openpyxl gave that first row - so the formats are identical.

Usage (in a report builder):

    pending = FastRows(ws_title, df_rest, first_row_number, date_cols)   # after writing row 1 with openpyxl
    data = wb_to_bytes(wb)
    data = inject(data, [pending])                                        # once, after saving
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

import numpy as np
import pandas as pd

_EXCEL_EPOCH = np.datetime64("1899-12-30T00:00:00")
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


@dataclass
class FastRows:
    sheet_title: str
    frame: pd.DataFrame                 # rows to add, columns in sheet order starting at first_col
    first_row: int                      # sheet row number of frame.iloc[0]
    date_cols: set = field(default_factory=set)   # column names written as Excel dates
    first_col: int = 1
    style_row: int | None = None        # row whose cell styles are copied (default: first_row - 1)


# ------------------------------------------------------------------ cell XML
def _column_cells(col: pd.Series, letter: str, rows: np.ndarray, style: str, as_date: bool) -> list:
    """One XML string per row for this column ('' for an empty cell)."""
    s_attr = f' s="{style}"' if style else ""
    n = len(col)
    out = [""] * n
    if as_date or pd.api.types.is_datetime64_any_dtype(col.dtype):
        t = pd.to_datetime(col, errors="coerce")
        if getattr(t.dt, "tz", None) is not None:
            t = t.dt.tz_localize(None)
        arr = t.to_numpy("datetime64[ns]")
        ok = ~np.isnat(arr)
        serial = (arr - _EXCEL_EPOCH) / np.timedelta64(1, "D")
        for i in np.flatnonzero(ok):
            out[i] = f'<c r="{letter}{rows[i]}"{s_attr}><v>{repr(float(serial[i]))}</v></c>'
        if s_attr:                       # empty date cells keep the date format, as openpyxl wrote them
            for i in np.flatnonzero(~ok):
                out[i] = f'<c r="{letter}{rows[i]}"{s_attr}/>'
        return out
    if pd.api.types.is_bool_dtype(col.dtype):
        for i, v in enumerate(col.to_numpy()):
            out[i] = f'<c r="{letter}{rows[i]}"{s_attr} t="b"><v>{1 if v else 0}</v></c>'
        return out
    if pd.api.types.is_numeric_dtype(col.dtype):
        arr = col.to_numpy(dtype=float)
        ok = np.isfinite(arr)
        is_int = pd.api.types.is_integer_dtype(col.dtype)
        vals = col.to_numpy()
        for i in np.flatnonzero(ok):
            v = int(vals[i]) if is_int else float(arr[i])
            out[i] = f'<c r="{letter}{rows[i]}"{s_attr}><v>{repr(v)}</v></c>'
        return out
    # mixed / text column: decide per value
    for i, v in enumerate(col.tolist()):
        if v is None:
            continue
        if isinstance(v, (bool, np.bool_)):
            out[i] = f'<c r="{letter}{rows[i]}"{s_attr} t="b"><v>{1 if v else 0}</v></c>'
        elif isinstance(v, (int, float, np.integer, np.floating)):
            fv = float(v)
            if np.isfinite(fv):
                out[i] = f'<c r="{letter}{rows[i]}"{s_attr}><v>{repr(int(v) if isinstance(v, (int, np.integer)) else fv)}</v></c>'
        elif isinstance(v, (pd.Timestamp, np.datetime64)) or hasattr(v, "isoformat") and not isinstance(v, str):
            ts = pd.Timestamp(v)
            if not pd.isna(ts):
                ts = ts.tz_localize(None) if ts.tzinfo else ts
                serial = (ts.to_datetime64() - _EXCEL_EPOCH) / np.timedelta64(1, "D")
                out[i] = f'<c r="{letter}{rows[i]}"{s_attr}><v>{repr(float(serial))}</v></c>'
        else:
            txt = _ILLEGAL.sub("", str(v))
            if txt != "":
                sp = ' xml:space="preserve"' if txt != txt.strip() else ""
                out[i] = f'<c r="{letter}{rows[i]}"{s_attr} t="inlineStr"><is><t{sp}>{escape(txt)}</t></is></c>'
    return out


def rows_xml(fr: FastRows, styles: dict) -> str:
    n = len(fr.frame)
    if not n:
        return ""
    rows = np.arange(fr.first_row, fr.first_row + n)
    cols = []
    for j, name in enumerate(fr.frame.columns):
        letter = col_letter(fr.first_col + j)
        cols.append(_column_cells(fr.frame.iloc[:, j], letter, rows, styles.get(letter, ""), name in fr.date_cols))
    return "".join(f'<row r="{r}">' + "".join(cells) + "</row>" for r, cells in zip(rows, zip(*cols)))


# ------------------------------------------------------------------ zip surgery
def _sheet_paths(z: zipfile.ZipFile) -> dict:
    """sheet title -> path of its XML inside the package."""
    wb = z.read("xl/workbook.xml").decode("utf8")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf8")
    rid_target = {m.group(1): m.group(2) for m in re.finditer(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels)}
    rid_target.update({m.group(2): m.group(1) for m in re.finditer(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', rels)})
    out = {}
    for m in re.finditer(r"<sheet\b[^>]*>", wb):
        tag = m.group(0)
        name = re.search(r'name="([^"]*)"', tag)
        rid = re.search(r'r:id="([^"]*)"', tag) or re.search(r'\bid="([^"]*)"', tag)
        if name and rid and rid.group(1) in rid_target:
            target = rid_target[rid.group(1)].lstrip("/")
            out[_unescape(name.group(1))] = target if target.startswith("xl/") else "xl/" + target
    return out


def _unescape(s: str) -> str:
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&")


def _row_styles(xml: str, row_no: int) -> dict:
    m = re.search(rf'<row\b[^>]*\br="{row_no}"[^>]*>(.*?)</row>', xml, flags=re.S)
    if not m:
        return {}
    styles = {}
    for c in re.finditer(r"<c\b([^>]*)>", m.group(1)):
        attrs = c.group(1)
        ref = re.search(r'\br="([A-Z]+)\d+"', attrs)
        st = re.search(r'\bs="(\d+)"', attrs)
        if ref:
            styles[ref.group(1)] = st.group(1) if st else ""
    return styles


def inject(xlsx: bytes, pending: list) -> bytes:
    """Add the pending rows to their sheets; returns the new workbook bytes."""
    pending = [p for p in pending if p is not None and len(p.frame)]
    if not pending:
        return xlsx
    src = zipfile.ZipFile(io.BytesIO(xlsx))
    paths = _sheet_paths(src)
    changed = {}
    for fr in pending:
        path = paths.get(fr.sheet_title)
        if not path:
            raise ValueError(f"Sheet not found: {fr.sheet_title}")
        xml = changed.get(path) or src.read(path).decode("utf8")
        styles = _row_styles(xml, fr.style_row or fr.first_row - 1)
        body = rows_xml(fr, styles)
        if "</sheetData>" in xml:
            xml = xml.replace("</sheetData>", body + "</sheetData>", 1)
        else:
            xml = xml.replace("<sheetData/>", "<sheetData>" + body + "</sheetData>", 1)
        last_row = fr.first_row + len(fr.frame) - 1
        last_col = col_letter(fr.first_col + len(fr.frame.columns) - 1)
        m = re.search(r'<dimension ref="([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?"', xml)
        if m:
            c2 = m.group(3) or m.group(1)
            r2 = int(m.group(4) or m.group(2))
            new_c2 = max(c2, last_col, key=lambda c: (len(c), c))
            xml = xml.replace(m.group(0), f'<dimension ref="{m.group(1)}{m.group(2)}:{new_c2}{max(r2, last_row)}"', 1)
        changed[path] = xml
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as dst:
        for item in src.infolist():
            data = changed[item.filename].encode("utf8") if item.filename in changed else src.read(item.filename)
            dst.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()
