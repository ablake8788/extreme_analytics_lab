"""
history_writer.py - saves every analysis ("scenario") and report to the report
history database (SQL Server, schema database/tables/titanium_analytics_history.sql).

Switched on by [history] enabled = true (config.local.ini). It never breaks the
app: if SQL Server is unreachable the analysis / report still works and only a
warning is logged (and returned as "history": {"error": ...}).

  upload / Live load  -> remember(): file name, Live site/point next to the upload
  /api/analyze        -> save_analysis():
                           now        ta.Site / ta.Sensor (found or added), ta.SourceFile
                                      (once per file + sensor), ta.AnalysisRun -> run id
                           background stg.RawReading + ta.usp_LoadRawReadings (new file only),
                                      ta.ResultFile (CSV) + stg.AnalysisResult +
                                      ta.usp_LoadAnalysisResults, ta.TimeGap
  /api/ai-report      -> save_reports(): ta.ReferenceDocument (once), ta.Report per file
"""
from __future__ import annotations

import contextvars
import dataclasses
import datetime as dt
import hashlib
import io
import json
import logging
import math
import re
import threading
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("history")

# stg.AnalysisResult columns, in the results file order
RESULT_COLUMNS = [
    "Timestamp", "Value", "AbnormalChangeFlag", "ConfirmedShiftFlag", "DeltaLower", "DeltaLower_pct",
    "DeltaUpper", "DeltaUpper_pct", "DeltaX", "EventEndTime", "EventStartTime", "ExtremeDirection",
    "ExtremeFlag", "FrequencyCount", "LowerLimit", "MaterialChangeFlag", "MaterialExtremeFlag",
    "MaterialityScore", "MeanZ_event", "MovingAverage", "PersistenceCount", "ROC", "ROC_MeanBaseline",
    "ROC_StdDev", "ROC_ZScore", "RollingStdDev", "State", "UpperLimit", "ZScore", "TimeGap_min", "Day/Night",
]
OUTSIDE_COLUMN = "OutsideTemperature"   # stg/ta.AnalysisResult column (schema 1.2) for the outside temperature
# step 2 / file columns kept on ta.Sensor (schema 1.2): normalised file column name -> ta.Sensor column
SENSOR_META = {"sensorid": "SensorExternalId", "sensorcategory": "SensorCategory", "sensorlocation": "SensorLocation",
               "location": "SensorLocation", "networkid": "NetworkId", "customer": "Customer",
               "customername": "Customer", "address": "Address"}
_META_SIZES = {"SensorExternalId": 64, "SensorCategory": 100, "SensorLocation": 300, "NetworkId": 64,
               "Customer": 150, "Address": 300}
_UNITS = {"fahrenheit": ("Temperature", "°F"), "celsius": ("Temperature", "°C"), "kelvin": ("Temperature", "K"),
          "percent": ("Percent", "%"), "%": ("Percent", "%"), "%rh": ("Humidity", "%RH"),
          "psi": ("Pressure", "psi"), "pa": ("Pressure", "Pa"), "kw": ("Power", "kW"), "kwh": ("Energy", "kWh"),
          "cfm": ("Airflow", "cfm"), "ppm": ("Concentration", "ppm")}
_threads: list[threading.Thread] = []


# ------------------------------------------------------------------ settings / connection
def _settings():
    from app.services.history_db import load_history_settings
    return load_history_settings()


def _connect(settings):
    from app.services.history_db import connect
    return connect(settings)


def is_enabled() -> bool:
    try:
        return _settings().enabled
    except Exception:
        return False


# ------------------------------------------------------------------ upload side-car
def _meta_path(upload_path: Path) -> Path:
    return upload_path.with_name(upload_path.name + ".meta.json")


def remember(upload_path, **info) -> None:
    """Keeps the original file name (upload) or the Live site / point next to the
    uploaded file, so the history knows where an analysed file came from."""
    try:
        _meta_path(Path(upload_path)).write_text(json.dumps(info, default=str), encoding="utf-8")
    except OSError:
        pass


def recall(upload_path) -> dict:
    try:
        return json.loads(_meta_path(Path(upload_path)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def forget(upload_path) -> None:
    try:
        _meta_path(Path(upload_path)).unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ helpers
def _sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _plain(v):
    """JSON / SQL friendly value (numpy -> python, NaN -> None)."""
    if v is None:
        return None
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, (np.floating, float)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(v, (pd.Timestamp, dt.datetime, dt.date)):
        return None if pd.isna(v) else str(v)
    return v


def _json_default(o):
    if isinstance(o, (set, tuple, np.ndarray)):
        return list(o)
    p = _plain(o)
    return str(o) if p is o else p


def _clean(obj):
    """NaN / inf -> null: SQL Server's ISJSON() rejects NaN."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, np.ndarray)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return None if math.isnan(f) or math.isinf(f) else f
    return obj


def _json(obj) -> str:
    return json.dumps(_clean(obj), default=_json_default, ensure_ascii=False, allow_nan=False)


def _text(v) -> str | None:
    """Value as text for a staging table (what a CSV cell would hold)."""
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return "True" if v else "False"
    if isinstance(v, (pd.Timestamp, dt.datetime)):
        return None if pd.isna(v) else pd.Timestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else repr(f)
    s = str(v).strip()
    return None if s in ("", "nan", "NaT", "None") else s[:60]


def _value_text(v) -> str | None:
    """Readings go into DECIMAL(12,4): plain notation, never 1e-05."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f"{f:.6f}"


def _day_night(v) -> str | None:
    s = str(v or "").strip().capitalize()
    return s if s in ("Day", "Night") else None


def _is_day_night(name: str) -> bool:
    return re.sub(r"[^a-z]", "", str(name).lower()) == "daynight"


def _dt(v):
    if v is None or str(v).strip() == "":
        return None
    try:
        t = pd.Timestamp(v)
    except (ValueError, TypeError):
        return None
    if pd.isna(t):
        return None
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.to_pydatetime().replace(microsecond=0)


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def split_channel(value_column: str) -> tuple[str, str]:
    """'AHU 1 (channel 0) [Fahrenheit]' -> ('AHU 1 (channel 0)', 'Fahrenheit')."""
    m = re.match(r"^(.*?)\s*\[([^\]]+)\]\s*$", value_column or "")
    return (m.group(1).strip(), m.group(2).strip()) if m else ((value_column or "Value").strip(), "")


def _equipment(channel: str) -> str:
    return re.sub(r"\s*\(.*\)\s*$", "", channel).strip() or channel


def build_info() -> dict:
    try:
        p = Path(__file__).resolve().parent.parent / "static" / "build_info.json"
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _first(cur):
    row = cur.fetchone()
    return None if row is None else row[0]


# ------------------------------------------------------------------ schema version
def schema_v12(cur) -> bool:
    """True when the database has the 1.2 columns (03_upgrade_history_v1_2.sql). Older databases
    keep working: the outside temperature and sensor details are then only in the results CSV."""
    try:
        cur.execute("SELECT COL_LENGTH('ta.AnalysisResult', 'OutsideTemperature')")
        return _first(cur) is not None
    except Exception:
        return False


def _norm(name) -> str:
    return "".join(ch for ch in str(name).lower() if ch.isalnum())


def sensor_meta(path: Path, sheet: str, filters: dict | None, summary: dict | None = None) -> dict:
    """Customer / Address / Network Id / Sensor location / SensorCategory / SensorID of the analysed
    readings (the file's columns, one value each in the step 2 choice) -> {ta.Sensor column: value}."""
    out = {}
    try:
        from app.services.data_loader import group_combos, read_sheet, read_table
        df = read_sheet(str(path), sheet) if sheet else read_table(str(path))
        want = {str(k): str(v) for k, v in (filters or {}).items() if v not in (None, "")}
        combos = [c["values"] for c in group_combos(df)
                  if all(str(c["values"].get(k, v)) == v for k, v in want.items())]
        if combos:
            for name in combos[0]:
                col = SENSOR_META.get(_norm(name))
                vals = {str(c.get(name)).strip() for c in combos if c.get(name) not in (None, "")}
                if col and len(vals) == 1 and col not in out:
                    out[col] = vals.pop()[:_META_SIZES[col]]
        for name in df.columns:                  # a column with one value in the whole file (no step 2 list)
            col = SENSOR_META.get(_norm(name))
            if col and col not in out and df[name].dtype == object:
                vals = df[name].dropna().astype(str).str.strip()
                vals = set(vals[vals != ""])
                if len(vals) == 1:
                    out[col] = vals.pop()[:_META_SIZES[col]]
    except Exception as exc:   # details are a bonus - never stop a save for them
        log.info("History: sensor details not read: %s", exc)
    if "SensorExternalId" not in out:
        series = (summary or {}).get("series") or []
        sid = str((series[0] if len(series) == 1 else {}).get("sensor_id") or "").strip()
        if sid and "sensor" not in sid.lower():
            out["SensorExternalId"] = sid[:64]
    return out


def outside_values(extras, n: int) -> tuple[str | None, list | None]:
    """(column name, values) of the outside temperature in the listing extras (aligned with the table)."""
    from app.services.data_loader import is_reference_name
    for name, vals in (extras or {}).items():
        if is_reference_name(name) and vals is not None and len(vals) == n and any(v is not None for v in vals):
            return str(name), list(vals)
    return None, None


# ------------------------------------------------------------------ site / sensor / file
def _site_id(cur, name: str, tz: str) -> int:
    cur.execute("SELECT SiteId FROM ta.Site WHERE SiteName = ?", name)
    sid = _first(cur)
    if sid is None:
        cur.execute("INSERT INTO ta.Site (SiteName, Timezone) OUTPUT INSERTED.SiteId VALUES (?, ?)", name, tz or "UTC")
        sid = _first(cur)
    return int(sid)


def _file_site(extras) -> str | None:
    """The Site of the analysed readings, when the file has a Site column with one value in them."""
    for name, vals in (extras or {}).items():
        if "".join(ch for ch in str(name).lower() if ch.isalnum()) in ("site", "sitename"):
            found = {str(v).strip() for v in vals if v not in (None, "")}
            return found.pop() if len(found) == 1 else None
    return None


def _sensor_id(cur, settings, value_column: str, origin: dict, timezone: str | None,
               meta: dict | None = None, v12: bool = False) -> int:
    """The ta.Sensor of the analysed readings (found or added). With schema 1.2 a file's SensorID
    tells apart two sensors with the same channel at one site, and the sensor's details are kept."""
    channel, unit = split_channel(value_column)
    channel = channel[:150]
    meta = dict(meta or {}) if v12 else {}
    ext = meta.get("SensorExternalId")
    live = origin.get("type") == "Live"
    if live:
        site = _site_id(cur, (origin.get("site_name") or origin.get("site_id") or "Live")[:100],
                        origin.get("timezone") or timezone or "UTC")
    elif origin.get("site_name"):   # an uploaded file with a Site column: that site's sensor
        site = _site_id(cur, str(origin["site_name"])[:100], origin.get("timezone") or timezone or "UTC")
    else:
        site = None
    if ext:                          # the file's SensorID: exactly that sensor
        if site is None:
            cur.execute("SELECT TOP (1) SensorId FROM ta.Sensor WHERE ChannelName = ? AND SensorExternalId = ? "
                        "ORDER BY SensorId", channel, ext)
        else:
            cur.execute("SELECT SensorId FROM ta.Sensor WHERE SiteId = ? AND ChannelName = ? AND SensorExternalId = ?",
                        site, channel, ext)
    elif site is not None:
        cur.execute("SELECT SensorId FROM ta.Sensor WHERE SiteId = ? AND ChannelName = ?", site, channel)
    else:   # an uploaded file: reuse a known sensor with this channel name (any site)
        cur.execute("SELECT TOP (1) SensorId FROM ta.Sensor WHERE ChannelName = ? ORDER BY SensorId", channel)
    sid = _first(cur)
    if sid is not None:
        if meta:                     # fill in details the sensor does not have yet
            cols = [c for c in meta if c != "SensorExternalId"]
            if cols:
                cur.execute("UPDATE ta.Sensor SET " + ", ".join(f"{c} = COALESCE({c}, ?)" for c in cols)
                            + " WHERE SensorId = ?", *[meta[c] for c in cols], int(sid))
        return int(sid)
    if site is None:
        site = _site_id(cur, settings.default_site or "Uploaded files", timezone or "UTC")
    unit = unit or (origin.get("units") or "")
    measurement, symbol = _UNITS.get(unit.strip().lower(), (origin.get("quantity") or "Value", None))
    equipment = origin.get("equipment") or _equipment(channel)
    extra = list(meta)
    cur.execute("INSERT INTO ta.Sensor (SiteId, EquipmentName, ChannelName, Measurement, UnitName, UnitSymbol"
                + "".join(f", {c}" for c in extra) + ") OUTPUT INSERTED.SensorId VALUES ("
                + ", ".join(["?"] * (6 + len(extra))) + ")",
                site, equipment[:100], channel, (measurement or "Value")[:50], unit[:30] or None, symbol,
                *[meta[c] for c in extra])
    return int(_first(cur))


def _source_file(cur, sensor_id: int, path: Path, origin: dict, sheet: str, header: dict) -> tuple[int, bool]:
    """(SourceFileId, raw readings still to load)."""
    data = path.read_bytes()
    sha = _sha(data)
    cur.execute("SELECT SourceFileId, LoadStatus FROM ta.SourceFile WHERE FileSha256 = ? AND SensorId = ?", sha, sensor_id)
    row = cur.fetchone()
    if row is not None:
        return int(row[0]), row[1] != "Loaded"
    live = origin.get("type") == "Live"
    name = (origin.get("filename") or path.name)[:260]
    if live and not name.lower().endswith(".csv"):
        name = (name[:255] + ".csv")
    ext = (Path(name).suffix or path.suffix or ".csv").lower()[:10]
    ref = _json({k: origin.get(k) for k in ("site_id", "site_name", "point_id", "point_name", "units",
                                            "timezone", "date_from", "date_to", "first", "last")}) if live else None
    cur.execute("INSERT INTO ta.SourceFile (SensorId, FileName, FileExtension, SheetName, FileSizeBytes, FileSha256, "
                "FileContent, HeaderJson, SourceType, SourceRef) OUTPUT INSERTED.SourceFileId "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                sensor_id, name, ext, (sheet or None), len(data), sha, data, _json(header),
                "Live" if live else "Upload", ref)
    return int(_first(cur)), True


# ------------------------------------------------------------------ analysis
@dataclasses.dataclass
class _Job:
    settings: object
    run_id: int
    source_file_id: int
    load_raw: bool
    path: Path
    sheet: str
    timestamp_column: str | None
    value_column: str
    table: pd.DataFrame
    day_night: list | None
    gaps: dict | None
    file_label: str
    filters: dict | None = None        # Site / SensorCategory chosen at step 2 (files with several)
    v12: bool = False                  # the database has the 1.2 columns (outside temperature ...)
    outside_column: str | None = None  # 'Outside Temperature [Fahrenheit]' when the file has one
    outside: list | None = None        # its value at each row of table


def save_analysis(path, data: dict, result, ext_params, chg_params, weights, gaps=None, extras=None,
                  user: str | None = None, timezone: str | None = None, on_demand: bool = False) -> dict | None:
    """Saves one analysis run. Returns {"run_id", "status"} or {"error"}; None when switched off
    (or, without on_demand, when [history] auto_save is false - then the user clicks Save to history)."""
    try:
        settings = _settings()
    except Exception as exc:
        return {"error": str(exc)}
    if not settings.enabled or not (on_demand or settings.auto_save):
        return None
    from app.services.data_loader import last_series_groups
    if len(set(last_series_groups() or [])) > 1:
        return {"error": "All sites is chosen at step 2 - choose one site to save it to history "
                         "(each site is saved as its own run)."}
    path = Path(path)
    try:
        origin = recall(path)
        file_site = _file_site(extras)
        if file_site and origin.get("type") != "Live":
            origin = dict(origin, site_name=file_site)      # runs go under the file's own Site
        value_column = data["value_column"]
        sheet = data.get("sheet") or ""
        summary = result.summary or {}
        tz = origin.get("timezone") or timezone
        header = {"columns": origin.get("columns"), "value_column": value_column,
                  "timestamp_column": data.get("timestamp_column") or None}
        info = build_info()
        filters = data.get("filters") if isinstance(data.get("filters"), dict) else None
        outside_col, outside = outside_values(extras, len(result.table))
        cn = _connect(settings)
        try:
            cur = cn.cursor()
            v12 = schema_v12(cur)
            meta = sensor_meta(path, sheet, filters, summary) if v12 and origin.get("type") != "Live" else {}
            sensor = _sensor_id(cur, settings, value_column, origin, tz, meta, v12)
            sfid, load_raw = _source_file(cur, sensor, path, origin, sheet, header)
            params = {k: v for k, v in data.items() if k != "token"}
            date_from, date_to = _dt(data.get("date_from")), _dt(data.get("date_to"))
            if date_from and date_to and date_from > date_to:
                date_from, date_to = date_to, date_from
            cur.execute(
                "INSERT INTO ta.AnalysisRun (SourceFileId, SensorId, SheetName, TimestampColumn, ValueColumn, "
                "DateFrom, DateTo, BaselineMethod, WindowSize, EwmaAlpha, K_E, K_P, N_P, N_M, K_M, N_Exit, "
                "PercentileP, K_IQR, RocWindow, RocBaselineWindow, RocK, FrequencyWindow, FrequencyMinCount, "
                "W_Magnitude, W_Duration, W_Frequency, MaxGapMinutes, SkippedReadings, ReadingsInFile, "
                "ParametersJson, SummaryJson, AppBuild, AppVersion, GitCommit"
                + (", RunBy" if user else "") + (", FiltersJson, OutsideColumn" if v12 else "")
                + ") OUTPUT INSERTED.AnalysisRunId VALUES ("
                + ", ".join(["?"] * (34 + (1 if user else 0) + (2 if v12 else 0))) + ")",
                sfid, sensor, (sheet or None) and sheet[:128], (data.get("timestamp_column") or None) and data["timestamp_column"][:150],
                value_column[:150],
                date_from, date_to, str(ext_params.baseline_method)[:20], int(ext_params.window),
                ext_params.ewma_alpha, ext_params.k_e, ext_params.k_p, ext_params.n_p, ext_params.n_m,
                ext_params.k_m, ext_params.n_exit, ext_params.percentile_p, ext_params.k_iqr,
                chg_params.roc_window, chg_params.roc_baseline_window, chg_params.roc_k,
                chg_params.frequency_window, chg_params.frequency_min_count,
                weights.w_magnitude, weights.w_duration, weights.w_frequency,
                float(getattr(ext_params, "max_gap_minutes", 0) or 0),
                _plain(summary.get("skipped_readings")), _plain(summary.get("readings_in_file")),
                _json(params), _json(summary),
                _plain(info.get("build")) if str(info.get("build", "")).isdigit() else None,
                (str(info.get("version"))[:20] if info.get("version") else None),
                (str(info.get("commit"))[:40] if info.get("commit") else None),
                *([user[:128]] if user else []),
                *([_json(filters) if filters else None, (outside_col or "")[:150] or None] if v12 else []))
            run_id = int(_first(cur))
            cn.commit()
        finally:
            cn.close()
    except Exception as exc:
        log.warning("History: analysis not saved: %s", exc)
        return {"error": _safe_msg(exc)}

    dn_col = next((c for c in (extras or {}) if _is_day_night(c)), None)
    day_night = list(extras[dn_col]) if dn_col else None
    job = _Job(settings, run_id, sfid, load_raw, path, sheet, data.get("timestamp_column") or None,
               value_column, result.table.copy(), day_night, gaps,
               _results_name(result.table, origin.get("filename") or path.stem),
               filters, v12, outside_col, outside)
    if settings.background:
        t = threading.Thread(target=_run_job, args=(job,), name=f"history-run-{run_id}", daemon=True)
        _threads.append(t)
        t.start()
        return {"run_id": run_id, "status": "saving"}
    ok = _run_job(job)
    return {"run_id": run_id, "status": "saved" if ok else "failed"}


def wait(timeout: float = 30.0) -> None:
    """Waits for background saves (tests, shutdown)."""
    for t in list(_threads):
        t.join(timeout)
        if not t.is_alive():
            _threads.remove(t)


def _safe_msg(exc) -> str:
    return str(exc).replace("\n", " ")[:300]


def _results_name(table: pd.DataFrame, base: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", str(base)).strip("_")[:60] or "results"
    try:
        ts = pd.to_datetime(table["Timestamp"])
        return f"extreme_results_{base}_{ts.min():%Y%m%d}-{ts.max():%Y%m%d}.csv"
    except Exception:
        return f"extreme_results_{base}.csv"


def _run_job(job: _Job) -> bool:
    # a fresh context: reading the file again must not touch the request's listing extras
    return contextvars.Context().run(_run_job_inner, job)


def _run_job_inner(job: _Job) -> bool:
    step = "connect"
    try:
        cn = _connect(job.settings)
    except Exception as exc:
        log.warning("History: run %s not completed (%s): %s", job.run_id, step, exc)
        return False
    try:
        cur = cn.cursor()
        if job.load_raw:
            step = "raw readings"
            _load_raw(cur, job)
            cn.commit()
        step = "results"
        _load_results(cur, job)
        cn.commit()
        if job.gaps and job.gaps.get("items"):
            step = "time gaps"
            _load_gaps(cur, job)
            cn.commit()
        return True
    except Exception as exc:
        log.warning("History: run %s not completed (%s): %s", job.run_id, step, exc)
        try:
            cn.rollback()
            cur = cn.cursor()
            cur.execute("UPDATE ta.AnalysisRun SET Status = 'Failed' WHERE AnalysisRunId = ?", job.run_id)
            if step == "raw readings":
                cur.execute("UPDATE ta.SourceFile SET LoadStatus = 'Failed', LoadMessage = ? WHERE SourceFileId = ?",
                            f"App load failed: {_safe_msg(exc)}"[:1000], job.source_file_id)
            cn.commit()
        except Exception:
            pass
        return False
    finally:
        try:
            cn.close()
        except Exception:
            pass


def _many(cur, sql: str, rows: list, batch: int = 5000, fast: bool = True) -> None:
    """Bulk insert; fast_executemany sends a whole batch in one round trip (not for MAX columns)."""
    try:
        cur.fast_executemany = fast
    except AttributeError:
        pass
    for i in range(0, len(rows), batch):
        cur.executemany(sql, rows[i:i + batch])


def _drain(cur) -> None:
    """Reads the procedure's result set(s) so the batch completes."""
    try:
        while True:
            try:
                cur.fetchall()
            except Exception:
                pass
            if not cur.nextset():
                break
    except Exception:
        pass


def raw_rows(job: _Job) -> list[tuple]:
    """The whole file's readings of the chosen column, as stg.RawReading rows (text)."""
    from app.services.data_loader import extract_series, last_extras, last_meta, read_sheet, read_table
    df = read_sheet(str(job.path), job.sheet) if job.sheet else read_table(str(job.path))
    times, values = extract_series(df, job.timestamp_column, job.value_column, filters=job.filters)
    meta = last_meta() or {}
    src = meta.get("source_rows") or list(range(2, len(values) + 2))
    utc = meta.get("utc_seconds")
    ctx = meta.get("context") or {}
    tz_col = next((c for c in ctx if str(c).strip().lower() in ("timezone", "time zone", "tz")), None)
    dn_col = next((c for c in ctx if _is_day_night(c)), None)
    _, outside = outside_values(last_extras(), len(values)) if job.v12 else (None, None)
    rows, seen = [], set()
    for i, (t, v) in enumerate(zip(times, values)):
        ts = pd.Timestamp(t) if t is not None and not (isinstance(t, float) and math.isnan(t)) else None
        r = int(src[i]) if src[i] is not None else i + 2
        if r in seen:
            continue
        seen.add(r)
        rows.append((job.source_file_id, r,
                     ts.strftime("%Y-%m-%d %H:%M:%S") if ts is not None and not pd.isna(ts) else None,
                     ts.strftime("%H:%M:%S") if ts is not None and not pd.isna(ts) else None,
                     (str(ctx[tz_col][i])[:64] if tz_col and ctx[tz_col][i] is not None else None),
                     (str(int(round(utc[i]))) if utc and utc[i] is not None else None),
                     (_day_night(ctx[dn_col][i]) if dn_col else None),
                     _value_text(v),
                     *([_value_text(outside[i]) if outside else None] if job.v12 else [])))
    return rows


def _load_raw(cur, job: _Job) -> None:
    rows = raw_rows(job)
    cur.execute("DELETE FROM stg.RawReading WHERE SourceFileId = ?", job.source_file_id)
    _many(cur, "INSERT INTO stg.RawReading (SourceFileId, SourceRowNumber, DateText, TimeText, TimezoneText, "
               "EpochText, DayNightText, ValueText" + (", OutsideTempText" if job.v12 else "") + ") VALUES ("
               + ", ".join(["?"] * (9 if job.v12 else 8)) + ")", rows)
    cur.execute("EXEC ta.usp_LoadRawReadings @SourceFileId = ?", job.source_file_id)
    _drain(cur)


def results_frame(job: _Job) -> pd.DataFrame:
    t = job.table.copy()
    t = t.loc[:, ~t.columns.duplicated(keep="last")]        # the engine repeats MaterialChangeFlag
    if job.day_night is not None and len(job.day_night) == len(t):
        t["Day/Night"] = [_day_night(v) for v in job.day_night]
    for c in RESULT_COLUMNS:
        if c not in t.columns:
            t[c] = None
    cols = list(RESULT_COLUMNS)
    if job.outside_column and job.outside is not None and len(job.outside) == len(t):
        t[job.outside_column] = [_num(v) for v in job.outside]      # results CSV: the file's own column name
        cols.append(job.outside_column)
    return t[cols]


def _load_results(cur, job: _Job) -> None:
    frame = results_frame(job)
    buf = io.StringIO()
    frame.to_csv(buf, index=False)
    data = buf.getvalue().encode("utf-8-sig")
    cur.execute("INSERT INTO ta.ResultFile (AnalysisRunId, FileName, Scope, FileSizeBytes, FileSha256, FileContent) "
                "OUTPUT INSERTED.ResultFileId VALUES (?, ?, 'all', ?, ?, ?)",
                job.run_id, job.file_label[:260], len(data), _sha(data), data)
    rfid = int(_first(cur))
    names = list(RESULT_COLUMNS) + ([OUTSIDE_COLUMN] if job.v12 else [])
    cols = ", ".join(f"[{c}]" for c in names)
    has_out = len(frame.columns) > len(RESULT_COLUMNS)
    rows = []
    for n, rec in enumerate(frame.itertuples(index=False, name=None), start=1):
        vals = [_text(v) for v in rec[:len(RESULT_COLUMNS)]]
        vals[1] = _value_text(rec[1])                       # Value -> DECIMAL(12,4)
        if job.v12:
            vals.append(_value_text(rec[-1]) if has_out else None)
        rows.append((rfid, n, *vals))
    _many(cur, f"INSERT INTO stg.AnalysisResult (ResultFileId, SourceRowNumber, {cols}) VALUES ("
               + ", ".join(["?"] * (2 + len(names))) + ")", rows)
    cur.execute("EXEC ta.usp_LoadAnalysisResults @ResultFileId = ?", rfid)
    _drain(cur)


def gap_rows(job: _Job) -> list[tuple]:
    g = job.gaps or {}
    interval = g.get("interval_minutes")
    rows = []
    for it in g.get("items") or []:
        est = next((v for k, v in it.items() if str(k).startswith("Est. missing")), None)
        ctx = {k: _plain(v) for k, v in it.items() if str(k).startswith(("Before: ", "After: "))}
        rows.append((job.run_id, int(it["Gap #"]),
                     _dt(it.get("Before timestamp")), _num(it.get("Before value")), _plain(it.get("Before source row")),
                     _dt(it.get("After timestamp")), _num(it.get("After value")), _plain(it.get("After source row")),
                     float(it.get("Gap minutes") or 0), _num(it.get("Gap hours")), _plain(est),
                     _plain(interval), str(g.get("measured_on") or "")[:12] or None,
                     _json(ctx) if ctx else None))
    return rows


def _load_gaps(cur, job: _Job) -> None:
    cur.execute("DELETE FROM ta.TimeGap WHERE AnalysisRunId = ?", job.run_id)
    _many(cur, "INSERT INTO ta.TimeGap (AnalysisRunId, GapNumber, BeforeTime, BeforeValue, BeforeSourceRow, "
               "AfterTime, AfterValue, AfterSourceRow, GapMinutes, GapHours, EstMissingReadings, IntervalMinutes, "
               "MeasuredOn, ContextJson) VALUES (" + ", ".join(["?"] * 14) + ")", gap_rows(job), fast=False)


# ------------------------------------------------------------------ reports
def save_reports(run_id, files: list[tuple[str, bytes]], facts: dict, text, location: str, units: str,
                 scope: str = "all", reference_path: Path | None = None, reference_text: str = "",
                 user: str | None = None, on_demand: bool = False) -> dict | None:
    """Saves the generated report files of one run. Returns {"report_ids"} or {"error"}; None when off / no run.
    text: the ReportText of the report, or the same as a dict. The same file is never saved twice for a run."""
    try:
        settings = _settings()
    except Exception as exc:
        return {"error": str(exc)}
    if not settings.enabled or not (on_demand or settings.auto_save):
        return None
    if isinstance(text, dict):
        text = ReportTextLike(**{k: text.get(k) for k in ("content", "source", "model", "removed_sentences", "note")})
    try:
        run_id = int(run_id)
    except (TypeError, ValueError):
        return None
    scope = scope if scope in ("all", "page", "file") else "all"
    try:
        cn = _connect(settings)
        try:
            cur = cn.cursor()
            cur.execute("SELECT 1 FROM ta.AnalysisRun WHERE AnalysisRunId = ?", run_id)
            if cur.fetchone() is None:
                return {"error": f"analysis run {run_id} is not in the history database"}
            cur.execute("SELECT TOP (1) ResultFileId FROM ta.ResultFile WHERE AnalysisRunId = ? ORDER BY ResultFileId DESC",
                        run_id)
            result_file = _first(cur)
            ref_id = _reference_document(cur, reference_path, reference_text)
            text_json = _json(dataclasses.asdict(text)) if dataclasses.is_dataclass(text) else None
            note = getattr(text, "note", "") or (
                f"{len(text.removed_sentences)} unverified sentence(s) removed" if getattr(text, "removed_sentences", None) else "")
            ids = []
            for name, data in files:
                cur.execute("SELECT ReportId FROM ta.Report WHERE AnalysisRunId = ? AND FileSha256 = ?", run_id, _sha(data))
                existing = _first(cur)
                if existing is not None:          # already saved (clicked twice)
                    ids.append(int(existing))
                    continue
                cur.execute(
                    "INSERT INTO ta.Report (AnalysisRunId, ResultFileId, ReferenceDocumentId, FileName, LocationLabel, "
                    "UnitsLabel, Scope, PeriodStart, PeriodEnd, AISource, AIModel, AINote, RemovedSentences, FactsJson, "
                    "ReportTextJson, FileSizeBytes, FileSha256, ReportContent" + (", GeneratedBy" if user else "")
                    + ") OUTPUT INSERTED.ReportId VALUES (" + ", ".join(["?"] * (18 + (1 if user else 0))) + ")",
                    run_id, result_file, ref_id, name[:260], (location or "")[:150] or None, (units or "")[:10] or None,
                    scope, _dt(facts.get("period_start")), _dt(facts.get("period_end")),
                    "openai" if getattr(text, "source", "") == "openai" else "built-in",
                    (getattr(text, "model", "") or None) if getattr(text, "source", "") == "openai" else None,
                    (note or "")[:500] or None, len(getattr(text, "removed_sentences", []) or []),
                    _json(facts), text_json, len(data), _sha(data), data, *([user[:128]] if user else []))
                ids.append(int(_first(cur)))
            cn.commit()
            return {"report_ids": ids, "run_id": run_id}
        finally:
            cn.close()
    except Exception as exc:
        log.warning("History: report not saved: %s", exc)
        return {"error": _safe_msg(exc)}


@dataclasses.dataclass
class ReportTextLike:
    content: dict | None = None
    source: str | None = "built-in"
    model: str | None = ""
    removed_sentences: list | None = None
    note: str | None = ""


def report_snapshot(facts: dict, text, location: str, units: str, scope: str) -> str:
    """What save_reports needs later (Save to history after the report was made), as JSON."""
    t = dataclasses.asdict(text) if dataclasses.is_dataclass(text) else dict(text or {})
    return _json({"facts": facts, "text": t, "location": location, "units": units, "scope": scope})


def _reference_document(cur, path: Path | None, text: str):
    if not path or not Path(path).exists():
        return None
    data = Path(path).read_bytes()
    sha = _sha(data)
    cur.execute("SELECT ReferenceDocumentId FROM ta.ReferenceDocument WHERE FileSha256 = ?", sha)
    rid = _first(cur)
    if rid is None:
        cur.execute("INSERT INTO ta.ReferenceDocument (FileName, FileSha256, FileContent, ExtractedText) "
                    "OUTPUT INSERTED.ReferenceDocumentId VALUES (?, ?, ?, ?)",
                    Path(path).name[:260], sha, data, text or None)
        rid = _first(cur)
    return int(rid)
