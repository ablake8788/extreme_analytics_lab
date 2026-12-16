"""
file_converter.py - the Utility tab: convert a sensor export file into the layout of a template.

  1. source file   any .xlsx / .xlsm / .csv export (e.g. 2_sensors_La-Z-Boy_last_4_months.xlsx)
  2. template      the target layout (e.g. La-Z-Boy_JB_Outside_Temperature_template.xlsx): its first
                   sheet gives the columns (header row + optional units row); its other sheets can be
                   used as lookup tables (e.g. "Daily Weather Reference": outside temperature per day)
  3. mapping       one rule per template column:
                     source   copy a source column
                     fixed    one value for every row (chosen from a list or typed)
                     per_key  a value per distinct value of a source column (e.g. Sensor location per SensorID)
                     lookup   a value from a template sheet, matched by date or exact value
                     db_outside  the outside temperature saved in the history database (converter_db.py),
                              by site, day and hour
                     date / time / epoch   derived from a date-time (or Date + Time) source column
                     empty    left blank
  4. result        .xlsx in the template layout (header + units row + rows, the template's other
                   sheets copied), saved in the converter folder - ready for Upload on the Analysis tab

Only reads the files it is given and writes the one result file.
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

MAX_CHOICES = 50          # distinct values offered in a dropdown
MODES = ("source", "fixed", "per_key", "lookup", "db_outside", "date", "time", "epoch", "empty")


class ConvertError(ValueError):
    """A problem the user can fix (shown as the message)."""


def norm(name) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


# ------------------------------------------------------------------ reading
def _rows_xlsx(path: Path, sheet: str | None):
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        names = wb.sheetnames
        ws = wb[sheet] if sheet and sheet in names else wb[names[0]]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        return names, ws.title, rows
    finally:
        wb.close()


def _rows_csv(path: Path):
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [[_csv_value(v) for v in r] for r in csv.reader(io.StringIO(text), dialect)]
    return [], "Sheet1", rows


_NUM = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _csv_value(v: str):
    v = v.strip()
    if v == "":
        return None
    if _NUM.match(v):
        try:
            f = float(v)
            return int(f) if f.is_integer() and "." not in v and "e" not in v.lower() else f
        except ValueError:
            return v
    return v


def _is_units_row(row, data_rows) -> bool:
    """Row 2 of an export: 'MM/DD/YYYY', 'hh:mm:ss', 'seconds', 'Fahrenheit' over number / date columns."""
    vals = [v for v in row if v not in (None, "")]
    if not vals or not all(isinstance(v, str) and len(v) <= 40 for v in vals):
        return False
    for j, v in enumerate(row):
        if v in (None, ""):
            continue
        below = [r[j] for r in data_rows[:20] if j < len(r) and r[j] not in (None, "")]
        if below and all(isinstance(b, (int, float, datetime, date, time)) for b in below):
            return True
    return False


def read_file(path, sheet: str | None = None) -> dict:
    """{sheets, sheet, columns, units, rows} - columns without a header are left out."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        sheets, title, rows = _rows_xlsx(path, sheet)
    elif ext == ".csv":
        sheets, title, rows = _rows_csv(path)
    else:
        raise ConvertError("Only .xlsx, .xlsm and .csv files can be converted.")
    while rows and all(v in (None, "") for v in rows[0]):       # leading empty rows
        rows.pop(0)
    if not rows:
        raise ConvertError("The sheet is empty.")
    header = rows[0]
    keep = [j for j, h in enumerate(header) if h not in (None, "") and str(h).strip()]
    if not keep:
        raise ConvertError("The first row has no column names.")
    columns, seen = [], Counter()
    for j in keep:
        name = str(header[j]).strip() if not isinstance(header[j], str) else header[j]
        seen[name] += 1
        columns.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    body = rows[1:]
    units = None
    if body and _is_units_row(body[0], body[1:]):
        units = [body[0][j] if j < len(body[0]) else None for j in keep]
        body = body[1:]
    data = []
    for r in body:
        vals = [r[j] if j < len(r) else None for j in keep]
        if any(v not in (None, "") for v in vals):
            data.append(vals)
    return {"sheets": sheets, "sheet": title, "columns": columns, "units": units, "rows": data}


def _kind(values) -> str:
    vals = [v for v in values if v not in (None, "")][:500]
    if not vals:
        return "empty"
    need = max(1, int(len(vals) * 0.9))            # a note row under a table does not change the kind
    if sum(isinstance(v, (datetime, date)) for v in vals) >= need:
        return "datetime"
    if sum(isinstance(v, time) for v in vals) >= need:
        return "time"
    if sum(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals) >= need:
        return "number"
    return "text"


def _show(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S") if (v.hour or v.minute or v.second) else v.strftime("%Y-%m-%d")
    if isinstance(v, (date, time)):
        return v.isoformat()
    if isinstance(v, float):
        return round(v, 6)
    return v


def describe(path, sheet: str | None = None, with_lookups: bool = False) -> dict:
    """What the page needs about a file: columns, units, kinds, dropdown values, a few rows."""
    f = read_file(path, sheet)
    cols, rows = f["columns"], f["rows"]
    info = []
    for j, c in enumerate(cols):
        col = [r[j] for r in rows]
        kind = _kind(col)
        counts = Counter(str(_show(v)) for v in col if v not in (None, ""))
        choices = [v for v, _ in counts.most_common(MAX_CHOICES)] if kind == "text" or len(counts) <= MAX_CHOICES else []
        info.append({"name": c, "units": (f["units"] or [None] * len(cols))[j], "kind": kind,
                     "distinct": len(counts), "choices": choices, "many": len(counts) > MAX_CHOICES,
                     "first": _show(next((v for v in col if v not in (None, "")), None))})
    out = {"sheets": f["sheets"], "sheet": f["sheet"], "columns": info, "row_count": len(rows),
           "has_units": f["units"] is not None,
           "sample": [[_show(v) for v in r] for r in rows[:5]]}
    if with_lookups:
        out["lookups"] = []
        for s in f["sheets"]:
            if s == f["sheet"]:
                continue
            try:
                ref = read_file(path, s)
            except ConvertError:
                continue
            out["lookups"].append({"sheet": s, "columns": ref["columns"], "row_count": len(ref["rows"]),
                                   "kinds": [_kind([r[j] for r in ref["rows"]]) for j in range(len(ref["columns"]))]})
    return out


# ------------------------------------------------------------------ values
def as_date(v):
    """A day from a date, date-time, Excel serial number or text."""
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 20000 <= v <= 80000:                                    # Excel serial day
            return (datetime(1899, 12, 30) + timedelta(days=float(v))).date()
        if v > 1e8:                                                # Unix seconds
            return datetime.fromtimestamp(float(v), tz=timezone.utc).date()
        return None
    s = str(v).strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%d.%m.%Y", "%m/%d/%y", "%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s[:19], fmt).date()
        except ValueError:
            continue
    return None


def as_time(v):
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.time().replace(microsecond=0)
    if isinstance(v, time):
        return v.replace(microsecond=0)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1:   # Excel fraction of a day
        secs = round(float(v) * 86400)
        return time(secs // 3600 % 24, secs // 60 % 60, secs % 60)
    s = str(v).strip()
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    return None


def _zone(name):
    if not name:
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(str(name).strip())
    except Exception:
        return None


def epoch(d, t, tz_name) -> int | None:
    """Unix seconds (UTC) of a local date + time in the given IANA time zone."""
    d = as_date(d)
    if d is None:
        return None
    t = as_time(t) or time(0, 0, 0)
    z = _zone(tz_name)
    if z is None:
        return None
    return int(datetime.combine(d, t).replace(tzinfo=z).timestamp())


def _key(v, by_date: bool):
    if by_date:
        return as_date(v)
    if v in (None, ""):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(_show(v)).strip().lower()


def _typed(text, kind: str | None):
    """A typed value as number / date when the template column holds those."""
    if text is None:
        return None
    if not isinstance(text, str):
        return text
    s = text.strip()
    if s == "":
        return None
    if kind == "number" and _NUM.match(s):
        f = float(s)
        return int(f) if f.is_integer() and "." not in s else f
    if kind == "datetime":
        d = as_date(s)
        return datetime.combine(d, time()) if d else s
    if kind == "time":
        return as_time(s) or s
    return s


# ------------------------------------------------------------------ convert
def suggest_mapping(src: dict, tpl: dict, template_path=None) -> dict:
    """A first mapping: same column names, date / time / epoch when only a date-time exists,
    per-key values learnt from the template, the outside temperature from a daily lookup sheet."""
    s_cols = [c["name"] for c in src["columns"]]
    by_norm = {norm(c): c for c in s_cols}
    s_kind = {c["name"]: c["kind"] for c in src["columns"]}
    dt_col = next((c for c in s_cols if s_kind[c] == "datetime" and norm(c) not in ("date",)), None) \
        or next((c for c in s_cols if s_kind[c] == "datetime"), None)
    date_col = by_norm.get("date") or dt_col
    time_col = by_norm.get("time")
    tz_col = next((c for c in s_cols if norm(c) in ("timezone", "tz")), None)
    out = {}
    for t in tpl["columns"]:
        name, n = t["name"], norm(t["name"])
        if n in by_norm:
            out[name] = {"mode": "source", "column": by_norm[n]}
        elif n == "date" and dt_col:
            out[name] = {"mode": "date", "column": dt_col}
        elif n == "time" and dt_col:
            out[name] = {"mode": "time", "column": dt_col}
        elif n.startswith("timestamp") and "utc" in n and date_col:
            out[name] = {"mode": "epoch", "column": date_col, "time_column": time_col or "",
                         "tz_column": tz_col or "", "tz": "" if tz_col else "America/New_York"}
        elif n in ("networkid",) and by_norm.get("sensorid"):
            out[name] = {"mode": "source", "column": by_norm["sensorid"]}
        else:
            out[name] = {"mode": "empty"}
            if len(t.get("choices") or []) == 1 and t.get("kind") == "text":     # e.g. Customer La-Z-Boy
                out[name] = {"mode": "fixed", "value": t["choices"][0]}
    # outside temperature: a template sheet with a date column and a temperature column
    for t in tpl["columns"]:
        if "outside" in norm(t["name"]) and out[t["name"]]["mode"] == "empty" and date_col:
            for lk in tpl.get("lookups") or []:
                kinds = dict(zip(lk["columns"], lk["kinds"]))
                key = next((c for c in lk["columns"] if kinds[c] == "datetime"), None) \
                    or next((c for c in lk["columns"] if norm(c) in ("date", "day")), None)
                unit = (t.get("units") or "").lower()
                temps = [c for c in lk["columns"] if kinds[c] == "number" and "temp" in c.lower()]
                val = next((c for c in temps if ("°f" in c.lower() or "(f)" in c.lower()) == unit.startswith("f")), None) \
                    or (temps[0] if temps else None)
                if key and val:
                    out[t["name"]] = {"mode": "lookup", "sheet": lk["sheet"], "key": key, "value": val,
                                      "match": date_col, "by_date": True}
                    break
    # per-key values the template itself shows (e.g. Sensor location per SensorID)
    if template_path:
        key_target = next((t["name"] for t in tpl["columns"] if norm(t["name"]) == "sensorid"), None)
        key_source = by_norm.get("sensorid")
        if key_target and key_source:
            learnt = learn_per_key(template_path, tpl.get("sheet"), key_target)
            src_keys = next((c["choices"] for c in src["columns"] if c["name"] == key_source), [])
            for t in tpl["columns"]:
                rule = out[t["name"]]
                vals = learnt.get(t["name"]) or {}
                if rule["mode"] == "empty" and vals and t["kind"] == "text":
                    rule.update({"mode": "per_key", "key": key_source,
                                 "values": {k: vals.get(k.strip().lower(), "") for k in src_keys}})
    return out


def learn_per_key(template_path, sheet, key_col: str) -> dict:
    """{template column: {key value (lower case): most common value}} from the template rows."""
    f = read_file(template_path, sheet)
    if key_col not in f["columns"]:
        return {}
    k = f["columns"].index(key_col)
    out = {}
    for j, c in enumerate(f["columns"]):
        if j == k:
            continue
        per = {}
        for r in f["rows"]:
            key = r[k]
            if key in (None, "") or r[j] in (None, ""):
                continue
            per.setdefault(str(key).strip().lower(), Counter())[str(_show(r[j]))] += 1
        if per:
            out[c] = {key: cnt.most_common(1)[0][0] for key, cnt in per.items()}
    return out


def _lookup_table(template_path, rule) -> dict:
    ref = read_file(template_path, rule.get("sheet"))
    if rule.get("key") not in ref["columns"] or rule.get("value") not in ref["columns"]:
        raise ConvertError(f"Lookup sheet '{rule.get('sheet')}' has no column '{rule.get('key')}' or '{rule.get('value')}'.")
    k, v = ref["columns"].index(rule["key"]), ref["columns"].index(rule["value"])
    by_date = bool(rule.get("by_date"))
    table = {}
    for r in ref["rows"]:
        key = _key(r[k], by_date)
        if key is not None and key not in table:
            table[key] = r[v]
    return table


def convert(source_path, template_path, mapping: dict, source_sheet=None, template_sheet=None,
            headers: dict | None = None, units: dict | None = None, limit: int | None = None) -> dict:
    """Builds the result rows. Returns {sheet, columns, units, rows, stats}."""
    src = read_file(source_path, source_sheet)
    tpl = read_file(template_path, template_sheet)
    tpl_desc_kind = {}
    for j, c in enumerate(tpl["columns"]):
        tpl_desc_kind[c] = _kind([r[j] for r in tpl["rows"][:500]])
    s_idx = {c: j for j, c in enumerate(src["columns"])}

    def col(name, required=True):
        if not name:
            if required:
                raise ConvertError("A mapping rule has no source column.")
            return None
        if name not in s_idx:
            raise ConvertError(f"The source file has no column '{name}'.")
        return s_idx[name]

    plan, stats = [], {}
    for t in tpl["columns"]:
        rule = dict(mapping.get(t) or {"mode": "empty"})
        mode = rule.get("mode", "empty")
        if mode not in MODES:
            raise ConvertError(f"Unknown rule '{mode}' for column '{t}'.")
        kind = tpl_desc_kind.get(t)
        if mode == "source":
            plan.append((t, mode, col(rule.get("column")), None))
        elif mode == "fixed":
            plan.append((t, mode, None, _typed(rule.get("value"), kind)))
        elif mode == "per_key":
            values = {str(k).strip().lower(): _typed(v, kind) for k, v in (rule.get("values") or {}).items()}
            plan.append((t, mode, col(rule.get("key")), values))
        elif mode == "lookup":
            plan.append((t, mode, col(rule.get("match")), (_lookup_table(template_path, rule), bool(rule.get("by_date")))))
        elif mode == "db_outside":
            if "_table" not in rule:
                raise ConvertError(f"'{t}': the outside temperature from the database was not loaded.")
            plan.append((t, mode, col(rule.get("date_column")),
                         (col(rule.get("time_column"), False), col(rule.get("site_column"), False),
                          str(rule.get("site") or "").strip().lower(), rule["_table"])))
        elif mode in ("date", "time"):
            plan.append((t, mode, col(rule.get("column")), None))
        elif mode == "epoch":
            if not rule.get("tz_column") and not rule.get("tz"):
                raise ConvertError(f"'{t}': choose the time zone column or type a time zone (e.g. America/New_York).")
            if rule.get("tz") and _zone(rule["tz"]) is None:
                raise ConvertError(f"'{t}': unknown time zone '{rule['tz']}' (use a name like America/New_York).")
            plan.append((t, mode, col(rule.get("column")),
                         (col(rule.get("time_column"), False), col(rule.get("tz_column"), False), rule.get("tz") or "")))
        else:
            plan.append((t, mode, None, None))
        stats[t] = {"mode": mode, "filled": 0, "missing": 0}

    out_rows = []
    rows = src["rows"] if limit is None else src["rows"][:limit]
    for r in rows:
        vals = []
        for t, mode, j, extra in plan:
            if mode == "source":
                v = r[j]
            elif mode == "fixed":
                v = extra
            elif mode == "per_key":
                k = _key(r[j], False)
                v = extra.get(k) if k is not None else None
            elif mode == "lookup":
                table, by_date = extra
                v = table.get(_key(r[j], by_date))
            elif mode == "db_outside":
                tj, sj, site, table = extra
                d = as_date(r[j])
                tm = as_time(r[tj]) if tj is not None else (as_time(r[j]) if isinstance(r[j], datetime) else None)
                s = str(r[sj]).strip().lower() if sj is not None and r[sj] not in (None, "") else site
                v = None
                if d is not None:
                    v = table.get((s, d, tm.hour)) if tm is not None else None
                    if v is None:
                        v = table.get((s, d, None))
            elif mode == "date":
                d = as_date(r[j])
                v = datetime.combine(d, time()) if d else None
            elif mode == "time":
                v = as_time(r[j])
            elif mode == "epoch":
                tj, zj, tz = extra
                v = epoch(r[j], r[tj] if tj is not None else (r[j] if isinstance(r[j], datetime) else None),
                          r[zj] if zj is not None and r[zj] else tz)
            else:
                v = None
            if isinstance(v, str) and v == "":
                v = None
            vals.append(v)
            st = stats[t]
            if v is None:
                st["missing"] += 1
            else:
                st["filled"] += 1
        out_rows.append(vals)
    head = [(headers or {}).get(t) or t for t in tpl["columns"]]
    unit_row = None
    if tpl["units"] is not None or any((units or {}).values()):
        base = tpl["units"] or [None] * len(tpl["columns"])
        unit_row = [((units or {}).get(t) if (units or {}).get(t) is not None else base[i]) or None
                    for i, t in enumerate(tpl["columns"])]
    return {"sheet": tpl["sheet"], "columns": head, "units": unit_row, "rows": out_rows,
            "stats": stats, "source_rows": len(src["rows"])}


# ------------------------------------------------------------------ writing
def _cell(ws, v):
    from openpyxl.cell import WriteOnlyCell
    if isinstance(v, datetime):
        c = WriteOnlyCell(ws, value=v)
        c.number_format = "mm/dd/yyyy" if not (v.hour or v.minute or v.second) else "mm/dd/yyyy hh:mm:ss"
        return c
    if isinstance(v, date):
        c = WriteOnlyCell(ws, value=datetime.combine(v, time()))
        c.number_format = "mm/dd/yyyy"
        return c
    if isinstance(v, time):
        c = WriteOnlyCell(ws, value=v)
        c.number_format = "hh:mm:ss"
        return c
    return v


def write_xlsx(result: dict, target: Path, template_path=None, copy_sheets: bool = True) -> Path:
    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet(result.get("sheet") or "Sheet1")
    bold = Font(bold=True)
    head = []
    for h in result["columns"]:
        c = WriteOnlyCell(ws, value=h)
        c.font = bold
        head.append(c)
    ws.append(head)
    if result.get("units"):
        ws.append(list(result["units"]))
    for r in result["rows"]:
        ws.append([_cell(ws, v) for v in r])
    if copy_sheets and template_path:
        src = openpyxl.load_workbook(str(template_path), read_only=True, data_only=True)
        try:
            for name in src.sheetnames[1:]:
                if name == result.get("sheet"):
                    continue
                w2 = wb.create_sheet(name)
                for i, r in enumerate(src[name].iter_rows(values_only=True)):
                    if i == 0:
                        cells = []
                        for v in r:
                            c = WriteOnlyCell(w2, value=v)
                            c.font = bold
                            cells.append(c)
                        w2.append(cells)
                    else:
                        w2.append([_cell(w2, v) for v in r])
        finally:
            src.close()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    wb.save(str(tmp))
    tmp.replace(target)
    return target


def safe_name(name: str, default: str = "converted.xlsx") -> str:
    name = Path(str(name or "").strip().replace("\\", "/")).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
    if not name:
        name = default
    if not name.lower().endswith(".xlsx"):
        name = re.sub(r"\.(xlsm|xls|csv)$", "", name, flags=re.I) + ".xlsx"
    return name[:150]
