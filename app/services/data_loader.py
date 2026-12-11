"""Reads an uploaded CSV/XLSX file into columns the engine can consume.

Supports two layouts:

1. Simple layout (original): one header row, then data.
       Date | SensorValue

2. Sensor-export layout (e.g. Jensen_Beach_AHU1_temperature.xlsx):
       Date       | Time     | Timezone         | Timestamp (UTC) | Day/Night | AHU 1 (channel 0)
       MM/DD/YYYY | hh:mm:ss |                  | seconds         |           | Fahrenheit      <- units row
       08/01/2025 | 11:29:27 | America/New_York | 1754062167      | Day       | 73.2236

   For this layout the loader:
     - detects and removes the units row, and appends the unit to measurement
       column names, e.g. "AHU 1 (channel 0) [Fahrenheit]"
     - combines Date + Time into a single "DateTime" column (local time)
     - orders rows by the UTC epoch column, so the repeated hour at the
       daylight-saving fall-back does not scramble the series
     - converts text numbers to real numbers
     - puts DateTime first and the measurement column second, so the UI
       pre-selects sensible defaults

Every function keeps the same name and signature as before, so the routes
(api.py) and the frontend need no changes.
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import math

import numpy as np
import pandas as pd


DATETIME_COL = "DateTime"

_DATE_NAMES = {"date", "day", "reading date"}
_TIME_NAMES = {"time", "time of day", "reading time"}
_EPOCH_HINTS = ("utc", "epoch", "unix")
_EPOCH_UNITS = {"seconds", "second", "s", "sec", "ms", "milliseconds"}


class DataLoadError(Exception):
    pass


_SRC_ROW = "__source_row__"


# Category columns (e.g. "Day/Night") that belong to the rows returned by the
# most recent extract_series() call in this request. api.py adds them to the
# analysis rows so the data listing can show and filter them.
_LAST_EXTRAS: contextvars.ContextVar = contextvars.ContextVar("last_extras", default=None)
_LAST_CATS: contextvars.ContextVar = contextvars.ContextVar("last_cats", default=None)
# "All sites": the group of each reading of the last extract_series() (aligned with it), or None
_LAST_GROUPS: contextvars.ContextVar = contextvars.ContextVar("last_groups", default=None)
ALL = "__all__"
MAX_CATEGORY_VALUES = 12

# Information columns of files that stack several sites / sensors, e.g.
#   Site | SensorCategory | SensorID | Date | Time | ... | AHU 1 (channel 0)
# GROUP columns pick the series to analyse (one site + one sensor category at a time);
# ID columns (one value per reading) are only shown. Names compared without case,
# spaces, "_" or "-".
# PRIMARY_NAMES name a series ("La-Z-Boy Pickerington - AHU1 temperature"); the other group
# columns (Customer, Address, Sensor location ...) only narrow the choice at step 2.
PRIMARY_NAMES = ("site", "sitename", "sensorcategory", "sensorname")
GROUP_NAMES = PRIMARY_NAMES + ("customer", "customername", "address", "sensorlocation", "location")
ID_NAMES = ("sensorid", "readingid", "deviceid", "pointid", "recordid")
MAX_GROUP_VALUES = 500
# ID columns that name a SENSOR or a network (the same ID on many readings) also get a step 2
# dropdown (one ID, or All). A per-reading ID (almost every value different) stays shown only.
PICK_ID_NAMES = ("sensorid", "networkid")
MAX_ID_CHOICES = 50


# An outside / outdoor temperature column: drawn in bright red on the charts of the other
# measurements (one value column is analysed; this one is shown beside it for reference).
REFERENCE_COLOR = "#ff1a1a"


def is_reference_name(name) -> bool:
    n = _norm(name)
    return (n.startswith(("outside", "outdoor")) and "temp" in n) or n.startswith(("oat", "outsideairtemp", "outdoorairtemp"))


def reference_column(df: pd.DataFrame, value_col) -> str | None:
    """The outside temperature column of the file (numeric, not the analysed column), or None."""
    return next((c for c in df.columns if c != value_col and is_reference_name(c)
                 and pd.api.types.is_numeric_dtype(df[c]) and df[c].notna().any()), None)


def _norm(name) -> str:
    return "".join(ch for ch in str(name).lower() if ch.isalnum())


def _sensor_id_column(df: pd.DataFrame, c) -> bool:
    """A SensorID column that names sensors: few values, each on many readings."""
    if _norm(c) not in PICK_ID_NAMES:
        return False
    vals = df[c].dropna().astype(str).str.strip()
    vals = vals[vals != ""]
    n = vals.nunique()
    return 1 <= n <= MAX_ID_CHOICES and n * 2 <= len(vals)


def group_columns(df: pd.DataFrame) -> list:
    """Columns that split the file into series (Site, SensorCategory, SensorID ...), in file order."""
    return [c for c in df.columns
            if (_norm(c) in GROUP_NAMES and not pd.api.types.is_numeric_dtype(df[c])
                and 1 <= df[c].dropna().astype(str).str.strip().nunique() <= MAX_GROUP_VALUES)
            or _sensor_id_column(df, c)]


def info_columns(df: pd.DataFrame) -> list:
    """Group columns + ID columns (SensorID, ...): shown in the listing and exports."""
    groups = group_columns(df)
    return [c for c in df.columns if c in groups or _norm(c) in ID_NAMES]


def group_values(df: pd.DataFrame) -> list:
    """[{"column", "values": [{"value", "count"}]}] for the step 2 dropdowns."""
    out = []
    for c in group_columns(df):
        counts = df[c].dropna().astype(str).str.strip().value_counts(sort=False)
        order = list(dict.fromkeys(df[c].dropna().astype(str).str.strip()))      # file order
        out.append({"column": str(c), "values": [{"value": v, "count": int(counts[v])} for v in order]})
    return out


def group_combos(df: pd.DataFrame) -> list:
    """The combinations of the group columns that occur in the file, with their row counts
    (file order), so a Sensor category list can follow the chosen Site."""
    cols = group_columns(df)
    if not cols:
        return []
    g = df[cols].astype(str).apply(lambda s: s.str.strip())
    counts = g.value_counts(sort=False)
    seen = list(dict.fromkeys(map(tuple, g.to_numpy().tolist())))
    return [{"values": dict(zip(map(str, cols), k)), "count": int(counts[k])} for k in seen]


def _filter_mask(df: pd.DataFrame, filters) -> pd.Series | None:
    """Rows matching {column: value} (blank / "All" = any). Unknown columns are ignored."""
    if not isinstance(filters, dict):
        return None
    mask = None
    for col, want in filters.items():
        if col not in df.columns or want is None or str(want).strip() in ("", "All", "__all__"):
            continue
        m = df[col].astype(str).str.strip() == str(want).strip()
        mask = m if mask is None else (mask & m)
    return mask


def filter_label(filters) -> str:
    if not isinstance(filters, dict):
        return ""
    return ", ".join(f"{k} = {v}" for k, v in filters.items() if v not in (None, "", "All", ALL))


def last_series_groups():
    """For "All sites": one label per reading of the last extract_series() ("La-Z-Boy Jensen Beach",
    or "Site - SensorCategory" when several columns are set to all), else None."""
    return _LAST_GROUPS.get()


def _all_columns(df: pd.DataFrame, filters) -> list:
    """Group columns set to "All" (ALL) that really hold several values."""
    if not isinstance(filters, dict):
        return []
    return [c for c, v in filters.items() if v == ALL and c in df.columns and c in group_columns(df)
            and df[c].dropna().astype(str).str.strip().nunique() > 1]


def _key_columns(rows: pd.DataFrame, all_cols: list) -> list:
    """The columns that name each separately analysed series when something is set to All.
    Site / SensorCategory name it; another column set to All (SensorID, Sensor location,
    Address, Customer ...) only counts when it splits the readings further, e.g. two sensors
    at one site - then the Site goes in front of it: "Site - SensorID"."""
    key = [c for c in all_cols if _norm(c) in PRIMARY_NAMES]
    extra = [c for c in all_cols if c not in key]

    def n(cols):
        return len(rows[cols].astype(str).drop_duplicates()) if cols else 1
    added = []
    for c in extra:
        if n(key + added + [c]) > n(key + added):
            added.append(c)
    if not added:
        return key
    site = [c for c in rows.columns if _norm(c) in ("site", "sitename") and c not in key]
    return site + key + added


def last_categories():
    """Names of the category columns (2-12 values, e.g. Day/Night) in the last extras:
    these get filter buttons in the data listing. Information columns do not."""
    return _LAST_CATS.get() or []


def last_extras():
    """Returns {column: [values...]} aligned with the last extract_series()
    result in this request, or None."""
    return _LAST_EXTRAS.get()


def reset_extras():
    _LAST_EXTRAS.set(None)
    _LAST_CATS.set(None)
    _LAST_GROUPS.set(None)
    _LAST_META.set(None)


def set_extras(extras):
    """Replace the category columns (used when readings are removed by Max time gap)."""
    _LAST_EXTRAS.set(extras or None)


# Per-reading details of the last extract_series() call: original file row,
# true UTC time (from an epoch column) and the file's other columns (Time,
# Timezone, Timestamp (UTC), Day/Night ...) - used for the gaps listing.
_LAST_META: contextvars.ContextVar = contextvars.ContextVar("last_meta", default=None)


def last_meta():
    return _LAST_META.get()


def category_columns(df: pd.DataFrame) -> list:
    """Text columns with a handful of repeating values (2 to 12), such as
    Day/Night. Single-value columns like Timezone are skipped."""
    cols = []
    for c in df.columns:
        if c == DATETIME_COL:
            continue
        s = df[c]
        if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s):
            continue
        if c.strip().lower() in _DATE_NAMES | _TIME_NAMES:
            continue
        vals = s.dropna()
        if vals.empty or not vals.map(lambda v: isinstance(v, str)).all():
            continue
        sample = vals.iloc[:50]
        if sample.map(_looks_like_value).mean() > 0.5:  # dates, times, numbers as text
            continue
        n = vals.astype(str).str.strip().nunique()
        if 2 <= n <= MAX_CATEGORY_VALUES and n < len(vals):
            cols.append(c)
    return cols


# --------------------------------------------------------------------------
# Public API (unchanged signatures)
# --------------------------------------------------------------------------

# ------------------------------------------------------------------ read cache
# Every button (analysis, reports, due diligence, evaluation, trends) reads the
# uploaded file again. Reading a 60,000-row Excel file takes seconds, so the last
# few files read are kept in memory - keyed by path, size and modified time, so a
# changed file is always read again. Callers get their own copy.
import os as _os
import threading as _threading
from collections import OrderedDict as _OrderedDict

_READ_CACHE: "_OrderedDict[tuple, pd.DataFrame]" = _OrderedDict()
_READ_LOCK = _threading.Lock()
READ_CACHE_SIZE = 4


def _cache_key(path: str, sheet: str):
    try:
        st = _os.stat(path)
    except OSError:
        return None
    return (_os.path.abspath(path), sheet or "", st.st_size, st.st_mtime_ns)


def _cached(path: str, sheet: str, loader):
    key = _cache_key(path, sheet)
    if key is not None:
        with _READ_LOCK:
            df = _READ_CACHE.get(key)
            if df is not None:
                _READ_CACHE.move_to_end(key)
                return df.copy()
    df = loader()
    if key is not None:
        with _READ_LOCK:
            _READ_CACHE[key] = df
            while len(_READ_CACHE) > READ_CACHE_SIZE:
                _READ_CACHE.popitem(last=False)
    return df.copy()


def clear_read_cache() -> None:
    with _READ_LOCK:
        _READ_CACHE.clear()


def excel_engine() -> str:
    """'calamine' (a fast Excel reader, 4-5x quicker than openpyxl and giving the
    same table) when the python-calamine package is installed, else 'openpyxl'."""
    global _ENGINE
    if _ENGINE is None:
        try:
            import python_calamine  # noqa: F401
            _ENGINE = "calamine"
        except Exception:  # noqa: BLE001
            _ENGINE = "openpyxl"
    return _ENGINE


_ENGINE = None


def read_excel_fast(src, **kw) -> pd.DataFrame:
    """pd.read_excel with the fast reader, falling back to openpyxl if it fails."""
    eng = excel_engine()
    if eng != "openpyxl":
        try:
            if hasattr(src, "seek"):
                src.seek(0)
            return pd.read_excel(src, engine=eng, **kw)
        except Exception:  # noqa: BLE001 - unusual file: the standard reader decides
            if hasattr(src, "seek"):
                src.seek(0)
    return pd.read_excel(src, engine="openpyxl", **kw)


def read_table(path: str) -> pd.DataFrame:
    return _cached(path, "", lambda: _read_table(path))


def read_sheet(path: str, sheet_name: str) -> pd.DataFrame:
    # the first sheet is what read_table reads too: share one cache entry
    try:
        sheets = list_sheets(path)
    except DataLoadError:
        sheets = []
    if sheets and sheet_name == sheets[0]:
        return read_table(path)
    return _cached(path, f"sheet:{sheet_name}", lambda: _read_sheet(path, sheet_name))


def _read_table(path: str) -> pd.DataFrame:
    lower = path.lower()
    try:
        if lower.endswith((".xlsx", ".xlsm")):
            raw = read_excel_fast(path)
        elif lower.endswith(".csv"):
            raw = pd.read_csv(path)
        else:
            raise DataLoadError("Unsupported file type. Use .csv, .xlsx, or .xlsm.")
    except DataLoadError:
        raise
    except Exception as exc:
        raise DataLoadError(f"Could not read file: {exc}")
    return normalize_layout(raw)


def _read_sheet(path: str, sheet_name: str) -> pd.DataFrame:
    try:
        raw = read_excel_fast(path, sheet_name=sheet_name)
    except Exception as exc:
        raise DataLoadError(f"Could not read sheet '{sheet_name}': {exc}")
    return normalize_layout(raw)


_SHEETS_CACHE: dict = {}


def list_sheets(path: str) -> list:
    if not path.lower().endswith((".xlsx", ".xlsm")):
        return []
    key = _cache_key(path, "sheets")
    if key is not None and key in _SHEETS_CACHE:
        return list(_SHEETS_CACHE[key])
    names = _list_sheets(path)
    if key is not None:
        if len(_SHEETS_CACHE) > 32:
            _SHEETS_CACHE.clear()
        _SHEETS_CACHE[key] = list(names)
    return names


def _list_sheets(path: str) -> list:
    # The sheet names are in xl/workbook.xml: read just that (openpyxl's ExcelFile also
    # scans every sheet - close to a minute for a 500,000-row workbook).
    try:
        import zipfile
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("xl/workbook.xml"))
        names = [el.get("name") for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "sheet" and el.get("name")]
        if names:
            return names
    except Exception:  # noqa: BLE001 - unusual file: the standard reader decides
        pass
    try:
        xl = pd.ExcelFile(path, engine="openpyxl")
        return xl.sheet_names
    except Exception as exc:
        raise DataLoadError(f"Could not open workbook: {exc}")


def column_names(df: pd.DataFrame) -> list:
    return [str(c) for c in df.columns]


def extract_series(df: pd.DataFrame, timestamp_col: str | None, value_col: str,
                   start=None, end=None, filters=None):
    """Returns (timestamps, values) as lists, in the file's time order.

    If no timestamp column is chosen but the loader built a DateTime column,
    DateTime is used automatically. A numeric epoch column (e.g.
    "Timestamp (UTC)") is converted to local date-times.

    start / end (optional, inclusive) limit the series to a time period.
    They accept anything pandas can parse, e.g. "2025-08-01T11:30" from an
    HTML datetime-local input. Blank values mean "no limit".

    filters (optional) {column: value} keeps only the readings of one site /
    sensor category, for files that stack several (see group_columns).
    """
    if value_col not in df.columns:
        raise DataLoadError(f"Value column '{value_col}' not found.")
    values = pd.to_numeric(df[value_col], errors="coerce")
    if values.isna().all():
        raise DataLoadError(f"Column '{value_col}' has no numeric data.")

    timestamps = _resolve_timestamps(df, timestamp_col)
    combined = pd.DataFrame({"ts": timestamps, "val": values}).dropna(subset=["val"])
    mask = _filter_mask(df, filters)
    if mask is not None:
        combined = combined[mask.loc[combined.index].to_numpy()]
        if combined.empty:
            raise DataLoadError(f"No readings in '{value_col}' for {filter_label(filters)}.")
    all_cols = _all_columns(df, filters)

    start_ts, end_ts = _parse_bound(start, "From"), _parse_bound(end, "To")
    if start_ts is not None or end_ts is not None:
        if start_ts is not None and end_ts is not None and start_ts > end_ts:
            raise DataLoadError("The 'From' time is after the 'To' time.")
        ts = _as_datetimes(combined["ts"])
        if ts is None or ts.isna().all():
            raise DataLoadError(
                "The time period filter needs a date/time column. "
                "Choose DateTime (or another date column) as the timestamp column."
            )
        mask = ts.notna()
        if start_ts is not None:
            mask &= ts >= start_ts
        if end_ts is not None:
            mask &= ts <= end_ts
        combined = combined[mask]
        if combined.empty:
            raise DataLoadError("No readings fall inside the selected time period.")

    groups = None
    key_cols = _key_columns(df.loc[combined.index], all_cols)
    if key_cols:   # "All sites": block by block in the order the sites first appear, time order inside
        # vectorised "Site - SensorID" label (a row-by-row join took minutes on 500k readings)
        parts = [df.loc[combined.index, c].astype(str).str.strip() for c in key_cols]
        key = parts[0].str.cat(parts[1:], sep=" - ") if len(parts) > 1 else parts[0]
        order = {k: i for i, k in enumerate(dict.fromkeys(key))}
        pos = np.argsort(key.map(order).to_numpy(), kind="stable")
        combined = combined.iloc[pos]
        groups = list(key.iloc[pos])
    _LAST_GROUPS.set(groups)

    info = info_columns(df)
    cats = [c for c in category_columns(df) if c not in info]
    cats += [c for c in all_cols if _norm(c) in PRIMARY_NAMES      # Site filter in the listing (not SensorID ...)
             and df[c].dropna().astype(str).str.strip().nunique() <= MAX_CATEGORY_VALUES]
    extras = {c: _text_list(df.loc[combined.index, c]) for c in info + cats}
    ref = reference_column(df, value_col)
    if ref is not None:   # outside temperature: numbers, shown in the listing and drawn on the charts
        vals = pd.to_numeric(df.loc[combined.index, ref], errors="coerce")
        extras[ref] = [None if pd.isna(v) else round(float(v), 4) for v in vals]
    _LAST_EXTRAS.set(extras or None)
    _LAST_CATS.set(cats)
    _LAST_META.set(_series_meta(df, combined.index, value_col))

    return list(combined["ts"]), list(combined["val"])


def _by_unique(col: pd.Series, conv) -> list:
    """[conv(v) for v in col], converting each distinct value once (a 500,000-reading
    file has only a few sites / sensors / Day-Night values)."""
    codes, uniques = pd.factorize(col, use_na_sentinel=True)
    mapped = [conv(u) for u in uniques] + [None]          # code -1 (blank) -> None
    return [mapped[k] for k in codes.tolist()]


def _text_list(col: pd.Series) -> list:
    return _by_unique(col, lambda v: None if _is_blank(v) else str(v).strip())


def _plain(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return float(v)
    if isinstance(v, (_dt.time, _dt.datetime, pd.Timestamp)):
        return str(v)
    return v if isinstance(v, (int, str, bool)) else str(v)


def _series_meta(df: pd.DataFrame, idx, value_col: str) -> dict:
    """File row, UTC seconds and the file's other columns for the chosen readings."""
    rows = df.attrs.get("source_rows")
    meta = {"source_rows": [int(rows[i]) for i in idx] if rows is not None and len(rows) == len(df) else None,
            "utc_seconds": None, "context": {}}
    epoch_col = df.attrs.get("epoch_column")
    if epoch_col and epoch_col in df.columns:
        s = pd.to_numeric(df.loc[idx, epoch_col], errors="coerce")
        if s.notna().all():
            scale = 1000.0 if s.gt(1e11).mean() > 0.5 else 1.0
            meta["utc_seconds"] = (s / scale).astype(float).tolist()
    measurement = {c for c in df.columns if c.endswith("]") and pd.api.types.is_numeric_dtype(df[c])}
    skip = {DATETIME_COL, value_col, df.attrs.get("date_column")} | measurement
    for c in df.columns:
        if c in skip or (pd.api.types.is_numeric_dtype(df[c]) and c != epoch_col):
            continue
        meta["context"][c] = _by_unique(df.loc[idx, c], _plain)
    return meta


def time_range(df: pd.DataFrame, timestamp_col: str | None, filters=None):
    """Returns (first, last, count) of the timestamp column as pandas
    Timestamps, or (None, None, count) if it is not a date/time column.
    filters: only the rows of one site / sensor category (see extract_series)."""
    mask = _filter_mask(df, filters)
    if mask is not None:
        df = df[mask.to_numpy()]
    ts = _as_datetimes(_resolve_timestamps(df, timestamp_col))
    valid = ts.dropna() if ts is not None else pd.Series(dtype="datetime64[ns]")
    if valid.empty:
        return None, None, int(len(df))
    return valid.min(), valid.max(), int(len(valid))


def _resolve_timestamps(df: pd.DataFrame, timestamp_col: str | None) -> pd.Series:
    if not timestamp_col and DATETIME_COL in df.columns:
        timestamp_col = DATETIME_COL
    if timestamp_col and timestamp_col in df.columns:
        return _to_timestamps(df, timestamp_col)
    return pd.Series(range(1, len(df) + 1), index=df.index)


def _as_datetimes(series: pd.Series):
    """Datetime version of a timestamp series, or None when the series is
    not date/time data (e.g. plain row numbers)."""
    s = pd.Series(series)
    if pd.api.types.is_datetime64_any_dtype(s):
        return s
    if pd.api.types.is_numeric_dtype(s):
        return None  # row index or plain numbers, not times
    return pd.to_datetime(s, errors="coerce")


def _parse_bound(value, label: str):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError):
        raise DataLoadError(f"Could not read the '{label}' time: {value}")
    return None if pd.isna(ts) else ts.tz_localize(None) if ts.tzinfo else ts


# --------------------------------------------------------------------------
# Layout normalization
# --------------------------------------------------------------------------

def normalize_layout(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    df = df.dropna(how="all").dropna(axis=1, how="all")
    df = df.loc[:, [not c.lower().startswith("unnamed:") or df[c].notna().any() for c in df.columns]]
    if df.empty:
        raise DataLoadError("The sheet has no data rows.")
    # line of each data row in the file (header = line 1); kept through sorting
    src_rows = (np.asarray(df.index) + 2) if isinstance(df.index, pd.RangeIndex) or pd.api.types.is_integer_dtype(df.index) \
        else np.arange(len(df)) + 2

    # 1. Units row directly under the header
    units: dict[str, str] = {}
    if _is_units_row(df):
        first = df.iloc[0]
        units = {c: str(first[c]).strip() for c in df.columns if isinstance(first[c], str)}
        df = df.iloc[1:].reset_index(drop=True)
        src_rows = src_rows[1:]
    else:
        df = df.reset_index(drop=True)
    df[_SRC_ROW] = src_rows

    # 2. Text that is really numbers -> numbers
    for col in df.columns:
        if df[col].dtype == object or pd.api.types.is_string_dtype(df[col]):
            converted = pd.to_numeric(df[col], errors="coerce")
            non_null = df[col].notna().sum()
            if non_null and converted.notna().sum() / non_null >= 0.95:
                df[col] = converted

    # 3. Epoch (UTC seconds) column, if any
    epoch_col = _find_epoch_col(df, units)

    # 4. Build DateTime from separate Date + Time columns
    date_col = _find_named(df, _DATE_NAMES)
    time_col = _find_named(df, _TIME_NAMES)
    built_datetime = False
    if date_col and time_col and DATETIME_COL not in df.columns:
        combined = _combine_date_time(df[date_col], df[time_col])
        if combined.notna().mean() >= 0.9:
            df.insert(0, DATETIME_COL, combined)
            built_datetime = True
    if not built_datetime and epoch_col and DATETIME_COL not in df.columns:
        df.insert(0, DATETIME_COL, _epoch_to_local(df[epoch_col], _single_timezone(df)))
        built_datetime = True

    # 5. Chronological order (UTC epoch is DST-safe; local time is not)
    if epoch_col:
        df = df.sort_values(epoch_col, kind="stable")
    elif built_datetime:
        df = df.sort_values(DATETIME_COL, kind="stable")
    df = df.reset_index(drop=True)

    # 6. Append units to measurement column names
    skip = {DATETIME_COL, date_col, time_col, epoch_col, _SRC_ROW}
    measurement_cols = [
        c for c in df.columns
        if c not in skip and pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
    ]
    renames = {c: f"{c} [{units[c]}]" for c in measurement_cols if units.get(c)}
    df = df.rename(columns=renames)
    measurement_cols = [renames.get(c, c) for c in measurement_cols]

    # 7. Column order: DateTime, measurements, everything else
    if built_datetime:
        rest = [c for c in df.columns if c != DATETIME_COL and c not in measurement_cols]
        df = df[[DATETIME_COL] + measurement_cols + rest]

    df.attrs["source_rows"] = df.pop(_SRC_ROW).to_numpy()
    df.attrs["units"] = units
    df.attrs["epoch_column"] = epoch_col
    df.attrs["date_column"] = date_col
    return df


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _is_blank(v) -> bool:
    if v is None:
        return True
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def _looks_like_value(v) -> bool:
    """True for anything that is data rather than a unit label."""
    if _is_blank(v):
        return False
    if not isinstance(v, str):
        return True
    s = v.strip()
    try:
        float(s)
        return True
    except ValueError:
        pass
    try:
        pd.to_datetime(s)
        return True
    except (ValueError, TypeError, OverflowError):
        return False


def _is_units_row(df: pd.DataFrame) -> bool:
    """Row 0 is a units row when every filled cell is a text label (not a
    number or date) sitting above a column of real data."""
    if len(df) < 3:
        return False
    first = df.iloc[0]
    below = df.iloc[1:51]
    checked = 0
    for col in df.columns:
        v = first[col]
        if _is_blank(v):
            continue
        checked += 1
        if not isinstance(v, str) or _looks_like_value(v):
            return False
        col_below = below[col].dropna()
        if col_below.empty:          # a unit over a column with no values (yet), e.g. an outside temperature
            continue                 # that is still being filled in - says nothing against a units row
        if col_below.map(_looks_like_value).mean() < 0.9:
            return False
    return checked > 0


def _find_named(df: pd.DataFrame, names: set) -> str | None:
    for c in df.columns:
        if c.strip().lower() in names:
            return c
    return None


def _find_epoch_col(df: pd.DataFrame, units: dict) -> str | None:
    for c in df.columns:
        if not pd.api.types.is_numeric_dtype(df[c]):
            continue
        named = any(h in c.lower() for h in _EPOCH_HINTS)
        unit_ok = units.get(c, "").strip().lower() in _EPOCH_UNITS
        if not (named or unit_ok):
            continue
        s = df[c].dropna()
        if s.empty:
            continue
        if s.between(1e9, 1e10).mean() > 0.95 or s.between(1e12, 1e13).mean() > 0.95:
            return c
    return None


def _single_timezone(df: pd.DataFrame) -> str | None:
    tz_col = _find_named(df, {"timezone", "time zone", "tz"})
    if not tz_col:
        return None
    zones = df[tz_col].dropna().astype(str).str.strip().unique()
    return zones[0] if len(zones) == 1 else None


def _epoch_to_local(series: pd.Series, tz: str | None) -> pd.Series:
    s = pd.to_numeric(series, errors="coerce")
    unit = "ms" if s.dropna().gt(1e11).mean() > 0.5 else "s"
    ts = pd.to_datetime(s, unit=unit, utc=True)
    if tz:
        try:
            ts = ts.dt.tz_convert(tz)
        except Exception:
            pass
    return ts.dt.tz_localize(None)


def _time_to_timedelta(v):
    if _is_blank(v):
        return pd.NaT
    if isinstance(v, _dt.datetime):
        v = v.time()
    if isinstance(v, _dt.time):
        return pd.Timedelta(hours=v.hour, minutes=v.minute, seconds=v.second, microseconds=v.microsecond)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 0 <= v < 1:  # Excel fraction of a day
            return pd.Timedelta(days=float(v))
        return pd.NaT
    try:
        return pd.to_timedelta(str(v).strip())
    except (ValueError, TypeError):
        try:
            t = pd.to_datetime(str(v).strip())
            return pd.Timedelta(hours=t.hour, minutes=t.minute, seconds=t.second)
        except (ValueError, TypeError):
            return pd.NaT


def _excel_serial(v) -> bool:
    """A date that Excel stored as a plain number (46181 = 2026-06-08): what a Date cell shows
    when someone has edited the sheet and its date format was lost on some rows."""
    return isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool) and 20000 <= v <= 80000


def _combine_date_time(dates: pd.Series, times: pd.Series) -> pd.Series:
    serial = dates.map(_excel_serial).astype(bool) if dates.dtype == object or pd.api.types.is_numeric_dtype(dates) else None
    if serial is not None and serial.any():
        d = pd.to_datetime(dates.where(~serial), errors="coerce")
        d[serial] = pd.to_datetime(pd.to_numeric(dates[serial]), unit="D", origin="1899-12-30")
    else:
        d = pd.to_datetime(dates, errors="coerce")
    if d.isna().mean() > 0.5:  # text dates like 08/01/2025
        d = pd.to_datetime(dates.astype(str), format="%m/%d/%Y", errors="coerce")
    vals = times.tolist()
    if vals and all(type(v) is _dt.time for v in vals):          # the usual case: Excel times
        secs = [v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6 for v in vals]
        t = pd.Series(pd.to_timedelta(secs, unit="s"), index=times.index)
    else:
        t = times.map(_time_to_timedelta)
    return d.dt.normalize() + pd.to_timedelta(t)


def _to_timestamps(df: pd.DataFrame, col: str) -> pd.Series:
    s = df[col]
    if col == df.attrs.get("epoch_column") or (
        pd.api.types.is_numeric_dtype(s) and s.dropna().between(1e9, 1e13).mean() > 0.95
    ):
        return _epoch_to_local(s, _single_timezone(df))
    if pd.api.types.is_datetime64_any_dtype(s):
        return s
    try:
        return pd.to_datetime(s)
    except Exception:
        return s  # fall back to raw values as labels
