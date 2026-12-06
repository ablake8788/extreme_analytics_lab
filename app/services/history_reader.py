"""
history_reader.py - read saved runs back from the history database (History tab).

  filters()                         sites and sensors that have saved runs
  list_runs(start, end, site, ...)  saved runs in a period of run dates (newest first)
  run_periods(run_id)               the months of data in one run (for the period list)
  build_report(run_id, start, end)  the "Generate report & chart" result rebuilt from the
                                    saved results: table, summary, settings, chart, Markdown

Nothing here writes to the database. Every query goes through _query(), so the tests
can answer with canned rows instead of SQL Server.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd

from app.services.history_writer import OUTSIDE_COLUMN, RESULT_COLUMNS

PERIODS = {   # run-date choices for the History tab: key -> label
    "today": "Today", "7d": "Last 7 days", "30d": "Last 30 days", "month": "This month",
    "lastmonth": "Last month", "year": "This year", "all": "All", "custom": "Custom dates",
}
FLAG_COLUMNS = ("AbnormalChangeFlag", "ConfirmedShiftFlag", "ExtremeFlag", "MaterialChangeFlag", "MaterialExtremeFlag")
MAX_RUNS = 500


# the SensorID of a run (files with a SensorID column keep it in the run's summary)
SENSOR_ID_SQL = "CASE WHEN ISJSON(ar.SummaryJson) = 1 THEN JSON_VALUE(ar.SummaryJson, '$.series[0].sensor_id') END"


class HistoryReadError(RuntimeError):
    """A message for the person using the app."""


def _settings():
    from app.services.history_db import load_history_settings
    return load_history_settings()


def _query(sql: str, *params) -> list[dict]:
    """Runs one SELECT and returns the rows as dicts."""
    from app.services.history_db import connect
    s = _settings()
    if not s.enabled:
        raise HistoryReadError("The history database is switched off ([history] enabled = false).")
    cn = connect(s)
    try:
        cur = cn.cursor()
        cur.execute(sql, *params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        cn.close()


def _plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    return v


def _row(d: dict) -> dict:
    return {k: _plain(v) for k, v in d.items()}


# ------------------------------------------------------------------ periods
def period_range(key: str, start: str | None = None, end: str | None = None,
                 today: date | None = None) -> tuple[date | None, date | None]:
    """First and last day (both included) of a run-date choice; (None, None) = all."""
    t = today or date.today()
    if key == "today":
        return t, t
    if key == "7d":
        return t - timedelta(days=6), t
    if key == "30d":
        return t - timedelta(days=29), t
    if key == "month":
        return t.replace(day=1), t
    if key == "lastmonth":
        last = t.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if key == "year":
        return t.replace(month=1, day=1), t
    if key == "custom":
        a = _day(start)
        b = _day(end)
        if a and b and a > b:
            a, b = b, a
        return a, b
    return None, None


def _day(v) -> date | None:
    if not v:
        return None
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise HistoryReadError(f"Not a date: {v} (use YYYY-MM-DD).") from None


def _utc_bounds(first: date | None, last: date | None) -> tuple[datetime | None, datetime | None]:
    """Local first/last day -> UTC [start, end) for RunAtUtc (stored as UTC without a zone)."""
    def utc(d):
        local = datetime(d.year, d.month, d.day).astimezone()          # this computer's time zone
        return local.astimezone(timezone.utc).replace(tzinfo=None)
    return (utc(first) if first else None), (utc(last + timedelta(days=1)) if last else None)


def _local(v):
    """RunAtUtc (UTC, no zone) -> this computer's local time, as text."""
    if not isinstance(v, datetime):
        return _plain(v)
    return v.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")


# ------------------------------------------------------------------ lists
def filters() -> dict:
    rows = _query(
        "SELECT DISTINCT si.SiteName, se.ChannelName, "
        f"{SENSOR_ID_SQL} AS SensorID "
        "FROM ta.AnalysisRun AS ar "
        "JOIN ta.Sensor AS se ON se.SensorId = ar.SensorId "
        "JOIN ta.Site AS si ON si.SiteId = se.SiteId "
        "ORDER BY si.SiteName, se.ChannelName")
    sites = sorted({r["SiteName"] for r in rows if r["SiteName"]})
    # one entry per sensor: the channel name, and the SensorID when the run was saved from a file that has one
    sensors = [{"site": r["SiteName"], "sensor": r["ChannelName"], "sensor_id": r.get("SensorID") or ""}
               for r in rows if r["ChannelName"]]
    return {"sites": sites, "sensors": sensors, "periods": [{"key": k, "label": v} for k, v in PERIODS.items()]}


def list_runs(first: date | None, last: date | None, site: str | None = None, sensor: str | None = None,
              sensor_id: str | None = None) -> list[dict]:
    a, b = _utc_bounds(first, last)
    rows = _query(
        f"SELECT TOP ({MAX_RUNS}) ar.AnalysisRunId, ar.RunAtUtc, ar.RunBy, ar.Status, ar.AppBuild, "
        "si.SiteName, se.ChannelName, se.UnitSymbol, sf.FileName, ar.ValueColumn, ar.BaselineMethod, "
        "x.Readings, x.FirstReading, x.LastReading, x.Extreme, "
        "(SELECT COUNT(*) FROM ta.Report AS rp WHERE rp.AnalysisRunId = ar.AnalysisRunId) AS Reports, "
        f"{SENSOR_ID_SQL} AS SensorID "
        "FROM ta.AnalysisRun AS ar "
        "JOIN ta.SourceFile AS sf ON sf.SourceFileId = ar.SourceFileId "
        "JOIN ta.Sensor AS se ON se.SensorId = ar.SensorId "
        "JOIN ta.Site AS si ON si.SiteId = se.SiteId "
        "OUTER APPLY (SELECT COUNT(*) AS Readings, MIN(r.ReadingTime) AS FirstReading, MAX(r.ReadingTime) AS LastReading, "
        "             SUM(CASE WHEN r.ExtremeFlag = 1 THEN 1 ELSE 0 END) AS Extreme "
        "             FROM ta.AnalysisResult AS r WHERE r.AnalysisRunId = ar.AnalysisRunId) AS x "
        "WHERE (? IS NULL OR ar.RunAtUtc >= ?) AND (? IS NULL OR ar.RunAtUtc < ?) "
        "  AND (? IS NULL OR si.SiteName = ?) AND (? IS NULL OR se.ChannelName = ?) "
        f"  AND (? IS NULL OR {SENSOR_ID_SQL} = ?) "
        "ORDER BY ar.RunAtUtc DESC, ar.AnalysisRunId DESC",
        a, a, b, b, site or None, site or None, sensor or None, sensor or None, sensor_id or None, sensor_id or None)
    out = []
    for r in rows:
        d = _row(r)
        d["RunAt"] = _local(r.get("RunAtUtc"))
        out.append(d)
    return out


def run_periods(run_id: int) -> dict:
    """The months of data in a run, for the report period list."""
    rows = _query(
        "SELECT YEAR(ReadingTime) AS Y, MONTH(ReadingTime) AS M, COUNT(*) AS Readings, "
        "MIN(ReadingTime) AS FirstReading, MAX(ReadingTime) AS LastReading, "
        "SUM(CASE WHEN ExtremeFlag = 1 THEN 1 ELSE 0 END) AS Extreme "
        "FROM ta.AnalysisResult WHERE AnalysisRunId = ? "
        "GROUP BY YEAR(ReadingTime), MONTH(ReadingTime) ORDER BY Y, M", int(run_id))
    months = []
    for r in rows:
        y, m = int(r["Y"]), int(r["M"])
        start = date(y, m, 1)
        end = (date(y + (m == 12), m % 12 + 1, 1))
        months.append({"key": f"{y:04d}-{m:02d}", "label": start.strftime("%B %Y"),
                       "start": start.isoformat(), "end": end.isoformat(),
                       "readings": int(r["Readings"] or 0), "extreme": int(r["Extreme"] or 0),
                       "first": _plain(r["FirstReading"]), "last": _plain(r["LastReading"])})
    first = months[0]["first"] if months else None
    last = months[-1]["last"] if months else None
    return {"run_id": int(run_id), "first": first, "last": last,
            "readings": sum(m["readings"] for m in months), "months": months}


# ------------------------------------------------------------------ one run
def schema_v12() -> bool:
    """The database has the 1.2 columns (outside temperature, sensor details)."""
    try:
        rows = _query("SELECT COL_LENGTH('ta.AnalysisResult', 'OutsideTemperature') AS N")
    except HistoryReadError:
        raise
    except Exception:
        return False
    return bool(rows) and rows[0].get("N") is not None


V12_RUN_COLUMNS = ("ar.OutsideColumn, ar.FiltersJson, se.SensorExternalId, se.SensorCategory, se.SensorLocation, "
                   "se.NetworkId, se.Customer, se.Address, ")


def run_info(run_id: int, v12: bool | None = None) -> dict:
    v12 = schema_v12() if v12 is None else v12
    rows = _query(
        "SELECT ar.AnalysisRunId, ar.RunAtUtc, ar.RunBy, ar.Status, ar.ValueColumn, ar.ParametersJson, "
        + (V12_RUN_COLUMNS if v12 else "") +
        "ar.SummaryJson, ar.MaxGapMinutes, ar.AppBuild, si.SiteName, se.ChannelName, se.UnitSymbol, sf.FileName "
        "FROM ta.AnalysisRun AS ar "
        "JOIN ta.SourceFile AS sf ON sf.SourceFileId = ar.SourceFileId "
        "JOIN ta.Sensor AS se ON se.SensorId = ar.SensorId "
        "JOIN ta.Site AS si ON si.SiteId = se.SiteId "
        "WHERE ar.AnalysisRunId = ?", int(run_id))
    if not rows:
        raise HistoryReadError(f"Run #{run_id} is not in the history database.")
    r = rows[0]
    for key in ("ParametersJson", "SummaryJson", "FiltersJson"):
        try:
            r[key] = json.loads(r[key]) if r.get(key) else {}
        except (TypeError, ValueError):
            r[key] = {}
    return r


def load_table(run_id: int, start: date | None = None, end: date | None = None, outside: bool = False) -> pd.DataFrame:
    """The saved results of a run (optionally [start, end)) in the engine's table layout.
    outside: also the saved outside temperature (schema 1.2) - in table.attrs["reference"] like a live
    analysis, so the charts, section 2b and the facts are the same; label from the run's OutsideColumn."""
    names = list(RESULT_COLUMNS) + ([OUTSIDE_COLUMN] if outside else [])
    cols = ", ".join("a.ReadingTime AS [Timestamp]" if c == "Timestamp" else
                     "a.DayNight AS [Day/Night]" if c == "Day/Night" else f"a.[{c}]" for c in names)
    a = datetime(start.year, start.month, start.day) if start else None
    b = datetime(end.year, end.month, end.day) if end else None
    rows = _query(f"SELECT {cols} FROM ta.AnalysisResult AS a WHERE a.AnalysisRunId = ? "
                  "AND (? IS NULL OR a.ReadingTime >= ?) AND (? IS NULL OR a.ReadingTime < ?) "
                  "ORDER BY a.RowNumber", int(run_id), a, a, b, b)
    t = pd.DataFrame(rows, columns=names)
    ref = None
    if outside:
        ref = [None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), 4)
               for v in t.pop(OUTSIDE_COLUMN)]
    for c in t.columns:
        if c in ("Timestamp", "EventStartTime", "EventEndTime"):
            t[c] = pd.to_datetime(t[c], errors="coerce")
        elif c in FLAG_COLUMNS:
            t[c] = t[c].map(lambda v: bool(v) if v is not None and not (isinstance(v, float) and math.isnan(v)) else False)
        elif c not in ("State", "ExtremeDirection", "Day/Night"):
            t[c] = pd.to_numeric(t[c].map(lambda v: float(v) if isinstance(v, Decimal) else v), errors="coerce")
    if ref is not None and any(v is not None for v in ref):
        t.attrs["reference"] = {"label": "Outside temperature", "values": ref}
    return t


def _attach_outside(t: pd.DataFrame, info: dict) -> None:
    """The red line's name: the outside temperature column of the analysed file."""
    ref = t.attrs.get("reference")
    if ref:
        ref["label"] = info.get("OutsideColumn") or ref["label"]


def _series_group(info: dict, t: pd.DataFrame, summary: dict, color_index: int) -> dict:
    """The chart's series name as the analysis showed it (saved in the run's summary), else Site + SensorID."""
    from app.services.report_generator import SERIES_COLORS
    saved = (info.get("SummaryJson") or {}).get("series") or [{}]
    one = saved[0] if len(saved) == 1 else {}
    sensor_id = str(one.get("sensor_id") or info.get("SensorExternalId") or "")
    return {"group": one.get("group") or info.get("SiteName") or "", "sensor_id": sensor_id, "row_count": len(t),
            "extreme_periods": int(summary.get("extreme_periods", 0) if summary else t["ExtremeFlag"].sum()),
            "color": SERIES_COLORS[int(color_index or 0) % len(SERIES_COLORS)]}


def gap_count(run_id: int, start: date | None, end: date | None) -> int:
    a = datetime(start.year, start.month, start.day) if start else None
    b = datetime(end.year, end.month, end.day) if end else None
    rows = _query("SELECT COUNT(*) AS N FROM ta.TimeGap WHERE AnalysisRunId = ? "
                  "AND (? IS NULL OR AfterTime >= ?) AND (? IS NULL OR AfterTime < ?)",
                  int(run_id), a, a, b, b)
    return int(rows[0]["N"] or 0) if rows else 0


def summary_from_table(t: pd.DataFrame, saved: dict, ext_params, skipped: int, whole: bool) -> dict:
    """The engine's summary, counted again over the (possibly shorter) period."""
    z = pd.to_numeric(t["ZScore"], errors="coerce").abs()
    state = t["State"].astype(str)
    out = {
        "row_count": int(len(t)),
        "readings_in_file": int(len(t)) + int(skipped),
        "baseline_method": (saved or {}).get("baseline_method") or ext_params.baseline_method,
        "extreme_periods": int(t["ExtremeFlag"].sum()),
        "persistent_periods": int((state == "Persistent").sum()),
        "confirmed_shift_periods": int((state == "Confirmed/Materialized Shift").sum()),
        "material_extreme_periods": int(t["MaterialExtremeFlag"].sum()),
        "abnormal_change_periods": int(t["AbnormalChangeFlag"].sum()),
        "material_change_periods": int(t["MaterialChangeFlag"].sum()),
        "max_gap_minutes": float(getattr(ext_params, "max_gap_minutes", 0) or 0),
        "skipped_readings": int(skipped),
        "max_gap_note": (saved or {}).get("max_gap_note") if whole else None,
        "max_abs_zscore": float(z.max()) if z.notna().any() else None,
    }
    if whole and saved and saved.get("readings_in_file"):
        out["readings_in_file"] = int(saved["readings_in_file"])
    series = (saved or {}).get("series")
    if isinstance(series, list) and len(series) == 1 and isinstance(series[0], dict):   # as the analysis showed it
        out["series"] = [dict(series[0], row_count=out["row_count"], extreme_periods=out["extreme_periods"])]
    return out


def build_report(run_id: int, start: date | None = None, end: date | None = None, color_index: int = 0) -> dict:
    """Everything "Generate report & chart" shows, rebuilt from a saved run.
    color_index: the run's colour when several runs are shown together (one per sensor)."""
    from app.routes.ai_report import file_base, period_tag
    from app.routes.api import params_from
    from app.services.report_generator import generate_markdown_report, render_chart_png

    v12 = schema_v12()
    info = run_info(run_id, v12)
    params = info.get("ParametersJson") or {}
    ext_params, chg_params, weights = params_from(params)
    if info.get("MaxGapMinutes") is not None and "max_gap_minutes" not in params:
        try:
            ext_params.max_gap_minutes = float(info["MaxGapMinutes"])
        except (AttributeError, TypeError, ValueError):
            pass
    t = load_table(run_id, start, end, outside=v12)
    _attach_outside(t, info)
    if len(t) < 2:
        raise HistoryReadError("No saved readings in this period - choose another period.")
    whole = start is None and end is None
    skipped = int((info.get("SummaryJson") or {}).get("skipped_readings") or 0) if whole else gap_count(run_id, start, end)
    summary = summary_from_table(t, info.get("SummaryJson") or {}, ext_params, skipped, whole)
    value_column = info.get("ValueColumn") or params.get("value_column") or "Value"
    from app.services.report_generator import SERIES_COLORS
    # the chart names the site and SensorID in its colour (as the analysis did)
    group = _series_group(info, t, summary, color_index)
    sensor_id = group["sensor_id"]
    t.attrs["series_groups"] = [group]
    source = info.get("FileName") or ""
    chart = render_chart_png(t, value_column, ext_params)
    markdown = generate_markdown_report(t, summary, ext_params, chg_params, value_column=value_column,
                                        source_filename=source)
    markdown = markdown.replace("\n---\n",
                                f"\n*Rebuilt from history run #{int(run_id)} (saved {_local(info.get('RunAtUtc'))}"
                                f"{' by ' + info['RunBy'] if info.get('RunBy') else ''}).*\n\n---\n", 1)
    ts = t["Timestamp"].dropna()
    first, last = (ts.min(), ts.max()) if len(ts) else ("", "")
    site = str(info.get("SiteName") or "")
    # runs saved per sensor ("All sites"): the files are named after the site, so the sensors' files differ
    base = file_base(site if site and site != "Uploaded files" and sensor_id else (source or value_column))
    return {
        "run": {"id": int(run_id), "site": info.get("SiteName"), "sensor": info.get("ChannelName"),
                "units": info.get("UnitSymbol"), "file": source, "value_column": value_column,
                "sensor_id": sensor_id, "color": SERIES_COLORS[int(color_index or 0) % len(SERIES_COLORS)],
                "run_at": _local(info.get("RunAtUtc")), "by": info.get("RunBy"),
                "reference_column": (t.attrs.get("reference") or {}).get("label"),
                "details": {k: info.get(k) for k in ("Customer", "Address", "NetworkId", "SensorLocation",
                                                      "SensorCategory") if info.get(k)}},
        "table": t, "summary": summary, "ext_params": ext_params, "chg_params": chg_params,
        "chart_png": chart, "markdown": markdown,
        "first": str(first)[:19], "last": str(last)[:19],
        "file_base": base, "period": period_tag(first, last),
        "base_name": f"{base}_report_{period_tag(first, last)}",
    }


def summary_chart(run_ids: list, start: date | None = None, end: date | None = None, include_rows: bool = False) -> dict:
    """One chart with every run's readings (e.g. the sensors of one file saved with "All sites"):
    each run in its own colour and lane, named "Site · SensorID" - like the analysis chart.
    Runs in run-number order, so the colours match the per-run reports (colour_index = position)."""
    from app.routes.api import params_from
    from app.services.report_generator import SERIES_COLORS, render_chart_png
    ids = sorted({int(x) for x in run_ids})[:len(SERIES_COLORS)]
    if len(ids) < 2:
        raise HistoryReadError("Tick at least two runs for a summary chart.")
    tables, groups, value_column, ext_params = [], [], "Value", None
    first, last = None, None
    v12 = schema_v12()
    for k, rid in enumerate(ids):
        info = run_info(rid, v12)
        params = info.get("ParametersJson") or {}
        if ext_params is None:
            ext_params, _, _ = params_from(params)
            value_column = info.get("ValueColumn") or params.get("value_column") or "Value"
        t = load_table(rid, start, end, outside=v12)
        _attach_outside(t, info)
        if not len(t):
            continue
        g = _series_group(info, t, None, k)
        g["group"] = g["group"] or f"Run #{rid}"
        g["run_id"] = rid
        groups.append(g)
        tables.append(t)
        ts = t["Timestamp"].dropna()
        if len(ts):
            first = ts.min() if first is None else min(first, ts.min())
            last = ts.max() if last is None else max(last, ts.max())
    if len(tables) < 2:
        raise HistoryReadError("Only one of these runs has readings in this period - no summary chart.")
    table = pd.concat(tables, ignore_index=True)
    table.attrs["series_groups"] = groups
    refs = [t.attrs.get("reference") for t in tables]
    if any(refs):          # each run's outside temperature in its own lane (as the analysis of "All sites")
        vals = [v for t, r in zip(tables, refs) for v in ((r or {}).get("values") or [None] * len(t))]
        table.attrs["reference"] = {"label": next(r["label"] for r in refs if r), "values": vals}
    png = render_chart_png(table, value_column, ext_params)
    out = {"chart_png": png, "runs": groups, "first": str(first)[:19], "last": str(last)[:19], "value_column": value_column}
    if include_rows:
        out["rows"], out["series"] = _combined_rows(tables, groups)
    return out


SERIES_COLS = {"value": "Value", "ma": "MovingAverage", "up": "UpperLimit", "lo": "LowerLimit",
               "flag": "ExtremeFlag", "state": "State", "z": "ZScore"}


def _combined_rows(tables: list, groups: list) -> tuple[list, list]:
    """Every run on one time line for the interactive summary chart: the readings are put on a common
    grid (the runs' reading interval), one row per time, one set of columns per run
    ("Value (La-Z-Boy Pickerington)", ...). ExtremeFlag / State of a row: any run's extreme."""
    from app.routes.api import _fast_records
    steps = []
    for t in tables:
        d = pd.to_datetime(t["Timestamp"]).sort_values().diff().dropna().dt.total_seconds() / 60
        if len(d):
            steps.append(float(d.median()))
    step = max(1, int(round(min(steps)))) if steps else 15
    labels, parts, series = [], [], []
    for t, g in zip(tables, groups):
        lab = g["group"] if g["group"] not in labels else f"{g['group']} #{g['run_id']}"
        labels.append(lab)
        x = t.assign(Timestamp=pd.to_datetime(t["Timestamp"]).dt.round(f"{step}min"))
        x = x.drop_duplicates("Timestamp").set_index("Timestamp")
        cols = {c: f"{c} ({lab})" for c in SERIES_COLS.values() if c in x.columns}
        parts.append(x[list(cols)].rename(columns=cols))
        series.append({"label": lab, "sensor_id": g.get("sensor_id") or "", "color": g["color"], "run_id": g["run_id"],
                       **{k: f"{v} ({lab})" for k, v in SERIES_COLS.items()}})
    comb = pd.concat(parts, axis=1).sort_index()
    flags = [comb[s_["flag"]].fillna(False).astype(bool) for s_ in series if s_["flag"] in comb.columns]
    comb["ExtremeFlag"] = pd.concat(flags, axis=1).any(axis=1) if flags else False
    state = pd.Series("Normal", index=comb.index, dtype=object)
    for s_ in reversed(series):                     # the first run's state wins where several are extreme
        if s_["flag"] in comb.columns and s_["state"] in comb.columns:
            m = comb[s_["flag"]].fillna(False).astype(bool)
            state[m] = comb.loc[m, s_["state"]]
    comb["State"] = state
    comb = comb.reset_index().rename(columns={"index": "Timestamp"})
    return _fast_records(comb), series
