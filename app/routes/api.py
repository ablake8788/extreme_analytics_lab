import os
import uuid
from pathlib import Path
import math
import pandas as pd
from flask import Blueprint, request, jsonify
from app.config import Config
from app.services.data_loader import read_table, read_sheet, list_sheets, column_names, extract_series, DataLoadError, group_values, group_combos
from app.services.data_loader import last_meta, last_extras, set_extras
from app.services import history_writer
import numpy as np
from app.services.extreme_change_engine import (
    ExtremeParams, ChangeParams, MaterialityWeights, run_analysis,
)
from app.services.extreme_change_engine import run_grouped_analysis as _run_grouped
from app.services.data_loader import last_series_groups as _last_series_groups

_engine_run_analysis = run_analysis


def run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=None):
    """The engine's run_analysis - with "All sites" chosen at step 2, each site is analysed
    on its own (see data_loader.extract_series / engine.run_grouped_analysis).
    Files with Site / SensorID columns: the result also says which site and sensor each
    block of rows is (summary["series"], table.attrs["series_groups"]) for the charts."""
    groups = _last_series_groups()
    if groups and len(groups) == len(values) and len(set(groups)) > 1:
        res = _run_grouped(timestamps, values, groups, ext_params, chg_params, weights, gap_times=gap_times)
    else:
        res = _engine_run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=gap_times)
    try:
        _attach_series(res, len(values), groups)
    except Exception:   # never break an analysis for the chart labels
        pass
    try:
        _attach_reference(res, len(values))
    except Exception:   # never break an analysis for the outside temperature line
        pass
    return res


def _attach_reference(res, n):
    """Outside temperature of each reading (when the file has it) for the report charts."""
    from app.services import data_loader as _dl
    ex = _dl.last_extras() or {}
    ref = next((c for c in ex if _dl.is_reference_name(c) and len(ex[c]) == n), None)
    if not ref:
        return
    vals = list(ex[ref])
    keep = getattr(res, "keep", None)
    if len(res.table) != n and keep is not None and len(keep) == n and int(np.sum(keep)) == len(res.table):
        vals = [v for v, k in zip(vals, keep) if k]          # readings removed by Max time gap are not in the table
    if len(vals) == len(res.table) and any(v is not None for v in vals):
        res.table.attrs["reference"] = {"label": ref, "values": vals}


def _attach_series(res, n, groups):
    from app.services import data_loader as _dl
    ex = _dl.last_extras() or {}
    id_col = next((c for c in ex if _dl._norm(c) in _dl.ID_NAMES and len(ex[c]) == n), None)
    site_cols = [c for c in ex if _dl._norm(c) in _dl.PRIMARY_NAMES and len(ex[c]) == n]
    if not id_col and not site_cols:
        return
    several = bool(groups) and len(groups) == n and len(set(groups)) > 1
    blocks, a = [], 0
    for i in range(1, n + 1):
        if i == n or (several and groups[i] != groups[a]):
            blocks.append((a, i))
            a = i
    per = res.summary.get("groups") if several else None
    series = []
    for k, (a, b) in enumerate(blocks):
        if several:
            label = groups[a]
        else:
            label = " - ".join(dict.fromkeys(str(v) for c in site_cols for v in {x for x in ex[c][a:b] if x}))
        ids = sorted({str(v) for v in (ex[id_col][a:b] if id_col else []) if v not in (None, "")})
        sensor = ids[0] if len(ids) == 1 else (f"{len(ids)} sensor IDs" if ids else "")
        if several and sensor and label.endswith(" - " + sensor):     # "Site - SensorID": the ID is shown on its own
            label = label[: -len(" - " + sensor)]
        rows = per[k]["row_count"] if per else len(res.table)
        extreme = per[k]["extreme_periods"] if per else res.summary.get("extreme_periods", 0)
        series.append({"group": label, "sensor_id": sensor, "row_count": int(rows), "extreme_periods": int(extreme)})
        if per:
            per[k]["sensor_id"] = sensor
    res.summary["series"] = series
    res.table.attrs["series_groups"] = series


from app.services.report_generator import (
    chart_png_base64, generate_markdown_report,
)

api_bp = Blueprint("api", __name__, url_prefix="/api")

ALLOWED_EXTENSIONS = (".csv", ".xlsx", ".xlsm")


@api_bp.post("/upload")
def upload():
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file selected."}), 400
    if not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
        return jsonify({"error": "Only .csv, .xlsx, or .xlsm files are supported."}), 400

    token = uuid.uuid4().hex
    ext = ".xlsx" if file.filename.lower().endswith((".xlsx", ".xlsm")) else ".csv"
    path = Config.UPLOAD_DIR / f"{token}{ext}"
    file.save(str(path))
    payload, status = upload_payload(path, file.filename)
    return jsonify(payload), status


def upload_payload(path, filename: str):
    """What the page needs after an upload (also used by the Utility tab's "Open in Analysis")."""
    path = Path(path)
    token, ext = path.stem, path.suffix
    try:
        sheets = list_sheets(str(path))
        if sheets:
            df = read_sheet(str(path), sheets[0])
        else:
            df = read_table(str(path))
        columns = column_names(df)
    except DataLoadError as exc:
        os.remove(path)
        return {"error": str(exc)}, 400
    history_writer.remember(path, type="Upload", filename=filename, columns=columns)

    return {
        "token": token + ext,
        "filename": filename,
        "sheets": sheets,
        "columns": columns,
        "row_count": len(df),
        "groups": group_values(df),     # Site / SensorCategory dropdowns at step 2 (files with several)
        "group_combos": group_combos(df),
    }, 200


@api_bp.get("/columns")
def columns():
    token = request.args.get("token", "")
    sheet = request.args.get("sheet", "")
    path = _resolve_path(token)
    if not path:
        return jsonify({"error": "Unknown or expired upload. Please upload the file again."}), 400
    try:
        df = read_sheet(str(path), sheet) if sheet else read_table(str(path))
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"columns": column_names(df), "groups": group_values(df), "group_combos": group_combos(df)})


@api_bp.get("/groups")
def groups():
    """Site / SensorCategory values of the file (for the step 2 dropdowns)."""
    path = _resolve_path(request.args.get("token", ""))
    if not path:
        return jsonify({"error": "Unknown or expired upload. Please upload the file again."}), 400
    sheet = request.args.get("sheet", "")
    try:
        df = read_sheet(str(path), sheet) if sheet else read_table(str(path))
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"groups": group_values(df), "group_combos": group_combos(df)})


def _max_gap(value) -> float:
    """Max time gap in minutes; blank or negative means off (0)."""
    if value is None or str(value).strip() == "":
        return 0.0
    v = float(value)
    return v if v > 0 else 0.0


def params_from(data: dict):
    """The three parameter objects from an analyze payload (missing values: Config defaults).
    Also used by the History tab to rebuild a saved run's report with its own settings."""
    ext_params = ExtremeParams(
        baseline_method=data.get("baseline_method", "bollinger"),
        window=int(data.get("window", Config.WINDOW)),
        ewma_alpha=float(data.get("ewma_alpha", Config.EWMA_ALPHA)),
        k_e=float(data.get("k_e", Config.K_E)),
        k_p=float(data.get("k_p", Config.K_P)),
        n_p=int(data.get("n_p", Config.N_P)),
        n_m=int(data.get("n_m", Config.N_M)),
        k_m=float(data.get("k_m", Config.K_M)),
        n_exit=int(data.get("n_exit", Config.N_EXIT)),
        percentile_p=float(data.get("percentile_p", Config.PERCENTILE_P)),
        k_iqr=float(data.get("k_iqr", Config.K_IQR)),
        max_gap_minutes=_max_gap(data.get("max_gap_minutes", Config.MAX_GAP_MINUTES)),
    )
    chg_params = ChangeParams(
        roc_window=int(data.get("roc_window", Config.ROC_WINDOW)),
        roc_baseline_window=int(data.get("roc_baseline_window", Config.ROC_BASELINE_WINDOW)),
        roc_k=float(data.get("roc_k", Config.ROC_K)),
        frequency_window=int(data.get("frequency_window", Config.FREQUENCY_WINDOW)),
        frequency_min_count=int(data.get("frequency_min_count", Config.FREQUENCY_MIN_COUNT)),
    )
    weights = MaterialityWeights(
        w_magnitude=float(data.get("w_magnitude", Config.W_MAGNITUDE)),
        w_duration=float(data.get("w_duration", Config.W_DURATION)),
        w_frequency=float(data.get("w_frequency", Config.W_FREQUENCY)),
    )
    return ext_params, chg_params, weights


def _load_series_and_params(data: dict):
    """Shared by /analyze and /report: resolves the upload, reads the
    chosen column as a series, and builds the three parameter objects from
    the request, falling back to Config defaults. Returns
    (timestamps, values, ext_params, chg_params, weights, filename)."""
    token = data.get("token", "")
    path = _resolve_path(token)
    if not path:
        raise DataLoadError("Unknown or expired upload. Please upload the file again.")

    sheet = data.get("sheet") or ""
    df = read_sheet(str(path), sheet) if sheet else read_table(str(path))
    timestamps, values = extract_series(
            df, data.get("timestamp_column") or None, data["value_column"],
            start=data.get("date_from") or None, end=data.get("date_to") or None,
            filters=data.get("filters") or None,
        )
    if len(values) < 5:
        raise DataLoadError("Need at least 5 numeric rows to run this analysis.")

    ext_params, chg_params, weights = params_from(data)

    return timestamps, values, ext_params, chg_params, weights, os.path.basename(str(path))


def _gap_times():
    """True UTC time of each reading (from an epoch column such as Timestamp (UTC)), or None."""
    meta = last_meta() or {}
    secs = meta.get("utc_seconds")
    return pd.to_datetime(secs, unit="s", utc=True) if secs else None


def _gaps_payload(timestamps, values, result, ext_params) -> tuple[dict | None, list]:
    """One item per reading removed by Max time gap (the reading before and the
    removed reading after the gap, side by side), and the removed readings as
    listing rows. Also keeps the Day/Night columns aligned with the kept rows."""
    keep = result.keep
    if keep is None or keep.all():
        return None, []
    meta = last_meta() or {}
    src = meta.get("source_rows") or [None] * len(values)
    ctx = meta.get("context") or {}
    gm = result.gap_minutes
    steps = gm[np.isfinite(gm)]
    interval = max(1, int(round(float(np.median(steps))))) if len(steps) else 15
    extras = last_extras() or {}
    removed_pos = np.flatnonzero(~keep)
    items, removed = [], []
    for n, i in enumerate(removed_pos, start=1):
        b = i - 1
        g = float(gm[i])
        item = {"Gap #": n,
                "Before timestamp": str(timestamps[b]), "Before value": float(values[b]), "Before source row": src[b],
                "After timestamp": str(timestamps[i]), "After value": float(values[i]), "After source row": src[i],
                "Gap minutes": round(g, 2), "Gap hours": round(round(g, 2) / 60, 4),
                f"Est. missing {interval}-min readings": int(g // interval)}
        for c, vals in ctx.items():
            item[f"Before: {c}"] = vals[b]
        for c, vals in ctx.items():
            item[f"After: {c}"] = vals[i]
        items.append(item)
        row = {"Timestamp": str(timestamps[i]), "Value": float(values[i]), "State": "Removed (time gap)",
               "TimeGap_min": round(g, 2)}
        row.update({c: v[i] for c, v in extras.items() if len(v) == len(values)})
        removed.append(row)
    if extras:   # the listing's Day/Night columns must match the kept rows only
        set_extras({c: [x for x, k in zip(v, keep) if k] for c, v in extras.items() if len(v) == len(values)})
    gaps = {"min_gap_minutes": float(ext_params.max_gap_minutes), "interval_minutes": interval,
            "measured_on": "UTC" if meta.get("utc_seconds") else "local time",
            "columns": list(items[0].keys()) if items else [], "items": items}
    return gaps, removed


@api_bp.post("/analyze")
def analyze():
    data = request.get_json(force=True)
    try:
        timestamps, values, ext_params, chg_params, weights, _ = _load_series_and_params(data)
        result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=_gap_times())
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400

    gaps, removed = _gaps_payload(timestamps, values, result, ext_params)
    history = _save_history(data, result, ext_params, chg_params, weights, gaps)

    if _is_large(result):       # many sensors: summary of each + the readings of one sensor
        from app.services import result_cache
        from app.services.data_loader import last_categories, reset_extras
        rid = result_cache.put(result.table, result.summary, last_extras(), last_categories(), gaps,
                               [_clean_record(r) for r in removed])
        reset_extras()
        out = _view_payload(rid, 0)
    else:
        out = {"summary": result.summary, "rows": _fast_records(result.table), "gaps": gaps,
               "removed_rows": [_clean_record(r) for r in removed]}
    if history is not None:
        out["history"] = history
    return jsonify(out)


def _is_large(result) -> bool:
    limit = int(getattr(Config, "LARGE_RESULT_ROWS", 0) or 0)
    groups = (result.summary or {}).get("groups") or []
    return limit > 0 and len(result.table) > limit and len(groups) > 1 \
        and sum(int(g.get("row_count") or 0) for g in groups) == len(result.table)


def _view_payload(rid: str, k: int) -> dict:
    """The /api/analyze answer for sensor k of a large result: the same keys as a normal
    analysis (so every panel works unchanged) plus "large" with every sensor's counts."""
    from app.services import result_cache
    entry = result_cache.get(rid)
    if entry is None:
        raise DataLoadError("These results are no longer in memory. Please run the analysis again.")
    table, extras, summary, gaps, removed = result_cache.view_parts(entry, k)
    rows = _fast_records(table)
    for name, vals in extras.items():          # Site / SensorID / Day/Night columns of the listing
        for row, v in zip(rows, vals):
            row[name] = v
    cats = set(entry["categories"])
    overall = {key: v for key, v in entry["summary"].items() if key not in ("groups",)}
    sensors = result_cache.overview(entry)
    return {"summary": summary, "rows": rows, "gaps": gaps, "removed_rows": removed,
            "category_columns": [c for c in extras if c in cats],
            "info_columns": [c for c in extras if c not in cats],
            "listing_columns": list(extras),
            "reference_column": next((c for c in extras if _dl_is_reference(c)), None),
            "large": {"result_id": rid, "index": k, "count": len(sensors),
                      "total_rows": int(len(entry["table"])), "overall": overall, "sensors": sensors}}


@api_bp.post("/analyze/view")
def analyze_view():
    """Readings of another sensor of a large result (see _view_payload)."""
    data = request.get_json(force=True) or {}
    try:
        out = _view_payload(str(data.get("result_id") or ""), int(data.get("series", 0)))
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (IndexError, ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(out)


def _save_history(data, result, ext_params, chg_params, weights, gaps):
    """Report history database (SQL Server) - only when [history] enabled = true."""
    try:
        path = _resolve_path(data.get("token", ""))
        if not path:
            return None
        from flask import session
        ctx = (last_meta() or {}).get("context") or {}
        tz_col = next((c for c in ctx if str(c).strip().lower() in ("timezone", "time zone", "tz")), None)
        tz = next((str(v) for v in (ctx.get(tz_col) or []) if v), None) if tz_col else None
        return history_writer.save_analysis(path, data, result, ext_params, chg_params, weights, gaps=gaps,
                                            extras=last_extras(), user=session.get("tal_user"), timezone=tz)
    except Exception as exc:   # never break the analysis because of the history
        return {"error": str(exc)[:300]}


@api_bp.post("/report")
def report():
    """Regenerates the analysis for the given parameters and returns a
    rendered chart (base64 PNG) plus a full Markdown findings/recommendations
    report — both derived generically from whatever data/params are given."""
    data = request.get_json(force=True)
    try:
        timestamps, values, ext_params, chg_params, weights, filename = _load_series_and_params(data)
        result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=_gap_times())
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400

    value_column = data.get("value_column", "Value")

    try:
        chart_b64 = chart_png_base64(result.table, value_column, ext_params)
        markdown = generate_markdown_report(
            result.table, result.summary, ext_params, chg_params,
            value_column=value_column, source_filename=_original_name(data, filename),
        )
    except Exception as exc:
        return jsonify({"error": f"Could not generate report: {exc}"}), 500

    from app.routes.ai_report import file_base, period_tag
    ts = pd.to_datetime(result.table["Timestamp"], errors="coerce").dropna()
    base = file_base(data.get("file_base") or _original_name(data, filename))
    period = period_tag(ts.min() if len(ts) else "", ts.max() if len(ts) else "")
    return jsonify({
        "chart_png_base64": chart_b64,
        "markdown": markdown,
        "summary": result.summary,
        "file_base": base,
        "period": period,
        "base_name": f"{base}_report_{period}",
    })


@api_bp.post("/report/files")
def report_files():
    """The Generated report as files, like the AI report: Word (.docx) and/or Excel (.xlsx).
    JSON: the analyze payload + location, units, format = docx | xlsx | both, include_data.
    Files are named <source file base>_report_<YYYYMMDD>-<YYYYMMDD>.docx / .xlsx and are opened,
    saved or downloaded through /api/ai-report/open|file|copy/<token>."""
    from pathlib import Path as _Path

    from app.ai_settings import load_ai_settings
    from app.routes import ai_report as ar
    from app.services.report_generator import render_chart_png
    from app.services.stat_report_files import build_docx, build_xlsx

    data = request.get_json(force=True) or {}
    fmt = str(data.get("format") or "both").strip().lower()
    if fmt not in ("docx", "xlsx", "both"):
        return jsonify({"error": "format must be docx, xlsx or both."}), 400
    try:
        timestamps, values, ext_params, chg_params, weights, filename = _load_series_and_params(data)
        result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=_gap_times())
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400

    value_column = data.get("value_column", "Value")
    filename = _original_name(data, filename)
    location = str(data.get("location") or "").strip()[:120] or value_column.split("[")[0].strip() or "Sensor"
    units = str(data.get("units") or "").strip()[:12]
    include_data = str(data.get("include_data", "1")).strip().lower() not in ("0", "false", "no")
    ts = pd.to_datetime(result.table["Timestamp"], errors="coerce").dropna()
    start, end = (str(ts.min()), str(ts.max())) if len(ts) else ("", "")
    base = f"{ar.file_base(data.get('file_base') or filename)}_report_{ar.period_tag(start, end)}"
    heading = f"{location} - Statistical report" + (f" ({units})" if units else "")
    try:
        chart = render_chart_png(result.table, value_column, ext_params)
        markdown = generate_markdown_report(result.table, result.summary, ext_params, chg_params,
                                            value_column=value_column, source_filename=filename)
        files = []
        if fmt in ("docx", "both"):
            files.append((base + ".docx", build_docx(markdown, chart, heading)))
        if fmt in ("xlsx", "both"):
            files.append((base + ".xlsx", build_xlsx(markdown, chart, result.table, include_data, heading)))
    except Exception as exc:
        return jsonify({"error": f"Could not build the report files: {exc}"}), 500

    s = load_ai_settings()
    facts = {"period_start": start, "period_end": end, "location": location, "units": units,
             "report_type": "statistical", "value_column": value_column, "source_file": filename,
             **{k: v for k, v in (result.summary or {}).items()}}
    text = {"content": None, "source": "built-in", "model": "", "removed_sentences": [],
            "note": "Statistical report (no AI)"}
    reports = []
    for name, blob in files:
        saved = ar._save_copy(s.output_folder, name, blob) if ar._mode() == "local" else ""
        token = ar._store(blob, name)
        ar._keep_snapshot(token, facts, text, location, units, "all")
        reports.append({"token": token, "filename": name, "size": len(blob), "saved_to": saved,
                        "kind": _Path(name).suffix.lstrip(".")})
    return jsonify({"reports": reports, "base_name": base, "can_open": ar._can_open(),
                    "folder": str(s.output_folder) if (ar._mode() == "local" and s.output_folder) else ""})


def _original_name(data: dict, fallback: str) -> str:
    """The uploaded file's own name (or the Live point), not the internal upload token."""
    try:
        path = _resolve_path(data.get("token", ""))
        return (history_writer.recall(path).get("filename") if path else None) or fallback
    except Exception:
        return fallback


def _fast_records(table: pd.DataFrame) -> list:
    """Rows as JSON-ready dicts (same output as str() on the time columns plus
    _clean_record on every row, done column by column - much faster)."""
    cols = {}
    for pos, c in enumerate(table.columns):
        col = table.iloc[:, pos]          # by position: duplicate names keep the last one, like to_dict
        if c in ("Timestamp", "EventStartTime", "EventEndTime"):
            vals = [None if v is None or (not isinstance(v, str) and pd.isna(v)) or str(v) in ("NaT", "None") else str(v)
                    for v in col.tolist()]
        elif pd.api.types.is_bool_dtype(col.dtype):
            vals = col.tolist()
        elif pd.api.types.is_numeric_dtype(col.dtype):
            arr = col.to_numpy()
            vals = col.astype(object).where(np.isfinite(arr.astype(float)), None).tolist()
        else:
            vals = [_clean_record({"v": v})["v"] for v in col.tolist()]
        cols[c] = vals                    # a duplicate name keeps its first position and the last values
    names = list(cols)
    return [dict(zip(names, row)) for row in zip(*cols.values())]


def _clean_record(r: dict) -> dict:
    out = {}
    for k, v in r.items():
        if isinstance(v, (float, int)) and not isinstance(v, bool):
            fv = float(v)
            out[k] = None if (math.isnan(fv) or math.isinf(fv)) else v
        elif hasattr(v, "item"):  # numpy scalar
            item = v.item()
            if isinstance(item, float) and (math.isnan(item) or math.isinf(item)):
                out[k] = None
            else:
                out[k] = item
        else:
            out[k] = v
    return out


def _resolve_path(token: str):
    if not token:
        return None
    safe = "".join(c for c in token if c.isalnum() or c == ".")
    if safe != token:
        return None
    path = Config.UPLOAD_DIR / token
    return path if path.exists() else None


# === TIME PERIOD FILTER (added by apply_time_filter.py) =====================
from flask import request as _tp_request, jsonify as _tp_jsonify
from app.services.data_loader import (
    read_sheet as _tp_read_sheet, read_table as _tp_read_table,
    time_range as _tp_time_range, DataLoadError as _TpDataLoadError,
)


@api_bp.get("/time_range")
def time_range_route():
    """First/last timestamp of the chosen timestamp column, used to pre-fill
    the From / To inputs."""
    token = _tp_request.args.get("token", "")
    sheet = _tp_request.args.get("sheet", "")
    ts_col = _tp_request.args.get("timestamp_column", "") or None
    path = _resolve_path(token)
    if not path:
        return _tp_jsonify({"error": "Unknown or expired upload. Please upload the file again."}), 400
    try:
        df = _tp_read_sheet(str(path), sheet) if sheet else _tp_read_table(str(path))
        try:
            filters = __import__('json').loads(_tp_request.args.get("filters") or "null")
        except ValueError:
            filters = None
        first, last, count = _tp_time_range(df, ts_col, filters if isinstance(filters, dict) else None)
    except _TpDataLoadError as exc:
        return _tp_jsonify({"error": str(exc)}), 400
    fmt = "%Y-%m-%dT%H:%M:%S"
    return _tp_jsonify({
        "is_datetime": first is not None,
        "start": first.strftime(fmt) if first is not None else None,
        "end": last.strftime(fmt) if last is not None else None,
        "count": count,
    })


# === DATA LISTING EXTRAS (added by apply_data_listing.py) ===================
# Adds category columns from the file (e.g. Day/Night) to each analysis row.
import json as _dl_json
from flask import request as _dl_request
from app.services.data_loader import last_extras as _dl_last_extras, reset_extras as _dl_reset_extras
from app.services.data_loader import last_categories as _dl_last_categories
from app.services.data_loader import is_reference_name as _dl_is_reference


@api_bp.before_request
def _dl_reset_before_request():
    _dl_reset_extras()


@api_bp.after_request
def _dl_add_category_columns(response):
    try:
        if _dl_request.method != "POST" or not response.is_json:
            return response
        extras = _dl_last_extras()
        if not extras:
            return response
        data = response.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list) or not data["rows"]:
            return response
        rows = data["rows"]
        cols = {name: values for name, values in extras.items() if len(values) == len(rows)}
        if not cols:
            return response
        for i, row in enumerate(rows):
            if isinstance(row, dict):
                for name, values in cols.items():
                    row[name] = values[i]
        cats = set(_dl_last_categories())
        data["category_columns"] = [c for c in cols if c in cats]        # filter buttons (Day/Night, ...)
        data["info_columns"] = [c for c in cols if c not in cats]        # shown only (Site, SensorCategory, SensorID)
        data["listing_columns"] = list(cols)                              # both, in the file's order
        ref = next((c for c in cols if _dl_is_reference(c)), None)
        if ref:
            data["reference_column"] = ref                                # outside temperature: red line on the charts
        response.set_data(_dl_json.dumps(data))
    except Exception:
        pass  # never break the analysis because of the listing extras
    finally:
        _dl_reset_extras()
    return response


# === Due diligence report (button under the AI report) =====================
@api_bp.post("/due-diligence")
def due_diligence_report():
    """Word report that recalculates the analysis independently, checks the
    data and the method, and gives findings, recommendations and a conclusion.
    JSON: the analyze payload + location, units, file_base. The file is named
    <source file base>_due_diligence_<YYYYMMDD>-<YYYYMMDD>.docx and is opened,
    saved or downloaded through /api/ai-report/open|file|copy/<token>."""
    from app.ai_settings import load_ai_settings
    from app.routes import ai_report as ar
    from app.services.due_diligence import build_due_diligence
    from app.services.report_generator import render_chart_png

    data = request.get_json(force=True) or {}
    try:
        timestamps, values, ext_params, chg_params, weights, filename = _load_series_and_params(data)
        result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=_gap_times())
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400

    value_column = data.get("value_column", "Value")
    filename = _original_name(data, filename)
    location = str(data.get("location") or "").strip()[:120] or value_column.split("[")[0].strip() or "Sensor"
    units = str(data.get("units") or "").strip()[:12]
    ts = pd.to_datetime(result.table["Timestamp"], errors="coerce").dropna()
    start, end = (str(ts.min()), str(ts.max())) if len(ts) else ("", "")
    name = f"{ar.file_base(data.get('file_base') or filename)}_due_diligence_{ar.period_tag(start, end)}.docx"
    try:
        chart = render_chart_png(result.table, value_column, ext_params)
        blob, summary = build_due_diligence(timestamps, values, result, ext_params, chg_params, weights,
                                            location=location, units=units, source_name=filename,
                                            value_column=value_column, chart_png=chart)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not build the due diligence report: {exc}"}), 500

    s = load_ai_settings()
    saved = ar._save_copy(s.output_folder, name, blob) if ar._mode() == "local" else ""
    token = ar._store(blob, name)
    return jsonify({"reports": [{"token": token, "filename": name, "size": len(blob), "saved_to": saved, "kind": "docx"}],
                    "summary": summary, "can_open": ar._can_open(),
                    "folder": str(s.output_folder) if (ar._mode() == "local" and s.output_folder) else ""})


# === Application performance evaluation report (panel under Due diligence) =============
@api_bp.post("/evaluation")
def evaluation_report():
    """Word report rating the application on this run's data (analytics, forecasting,
    predictive maintenance) with the evidence. JSON: the analyze payload + location,
    units, file_base. Named <source base>_evaluation_<YYYYMMDD>-<YYYYMMDD>.docx."""
    from app.ai_settings import load_ai_settings
    from app.routes import ai_report as ar
    from app.services.app_evaluation import build_evaluation

    data = request.get_json(force=True) or {}
    try:
        timestamps, values, ext_params, chg_params, weights, filename = _load_series_and_params(data)
        result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=_gap_times())
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400
    value_column = data.get("value_column", "Value")
    filename = _original_name(data, filename)
    location = str(data.get("location") or "").strip()[:120] or value_column.split("[")[0].strip() or "Sensor"
    units = str(data.get("units") or "").strip()[:12]
    ts = pd.to_datetime(result.table["Timestamp"], errors="coerce").dropna()
    start, end = (str(ts.min()), str(ts.max())) if len(ts) else ("", "")
    name = f"{ar.file_base(data.get('file_base') or filename)}_evaluation_{ar.period_tag(start, end)}.docx"
    try:
        blob, summary = build_evaluation(timestamps, values, result, ext_params, chg_params, weights,
                                         location=location, units=units, source_name=filename, value_column=value_column)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not build the evaluation report: {exc}"}), 500
    s = load_ai_settings()
    saved = ar._save_copy(s.output_folder, name, blob) if ar._mode() == "local" else ""
    token = ar._store(blob, name)
    return jsonify(_json_safe({"reports": [{"token": token, "filename": name, "size": len(blob), "saved_to": saved, "kind": "docx"}],
                               "summary": summary, "can_open": ar._can_open(),
                               "folder": str(s.output_folder) if (ar._mode() == "local" and s.output_folder) else ""}))


# === Trends, forecast and questions (panel under Due diligence) =============
def _with_outside(table: pd.DataFrame) -> pd.DataFrame:
    """The analysis table with the file's outside temperature as a column (for the facts the AI reads)."""
    t = table.loc[:, ~table.columns.duplicated()].copy()      # the engine table repeats a flag column
    ref = table.attrs.get("reference") or {}
    if ref and len(ref.get("values") or []) == len(t):
        t[ref["label"]] = pd.to_numeric(pd.Series(ref["values"], index=t.index, dtype="object"), errors="coerce")
    return t


def _analysis_for_insights(data: dict):
    timestamps, values, ext_params, chg_params, weights, filename = _load_series_and_params(data)
    result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=_gap_times())
    return result, ext_params, _original_name(data, filename)


@api_bp.post("/insights")
def insights():
    """Monthly figures, next-day expected range, early warnings and signals
    (trend_insights.py) for the current analysis. JSON: the analyze payload + units."""
    from app.services.trend_insights import compute_insights
    data = request.get_json(force=True) or {}
    try:
        result, _, _ = _analysis_for_insights(data)
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400
    try:
        out = compute_insights(result.table, str(data.get("units") or "")[:12])
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not calculate the trends: {exc}"}), 500
    return jsonify(_json_safe(out))


@api_bp.post("/insights-report")
def insights_report():
    """Word report of the "Trends, forecast and questions" panel: signals, monthly figures,
    next-day expected range, early warnings and the questions asked with their answers.
    JSON: the analyze payload + location, units, file_base, qa [{question, answer, source, model}].
    Named <source base>_trends_<YYYYMMDD>-<YYYYMMDD>.docx. Also returns the insights for the page."""
    from app.ai_settings import load_ai_settings
    from app.routes import ai_report as ar
    from app.services.trend_insights import compute_insights
    from app.services.trends_report import build_trends_report
    from app.services.report_generator import render_chart_png
    data = request.get_json(force=True) or {}
    try:
        result, ext_used, filename = _analysis_for_insights(data)
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400
    value_column = data.get("value_column", "Value")
    location = str(data.get("location") or "").strip()[:120] or value_column.split("[")[0].strip() or "Sensor"
    units = str(data.get("units") or "").strip()[:12]
    qa = []
    for x in (data.get("qa") or [])[:30]:
        if isinstance(x, dict) and str(x.get("question") or "").strip():
            qa.append({"question": str(x.get("question"))[:1000], "answer": str(x.get("answer") or "")[:8000],
                       "source": str(x.get("source") or "")[:20], "model": str(x.get("model") or "")[:60]})
    try:
        ins = _json_safe(compute_insights(result.table, units))
        series = (result.summary or {}).get("series") or []
        series_chart = None
        if series:                     # readings by site / SensorID, one colour each (same chart as the other reports)
            try:
                series_chart = render_chart_png(result.table, value_column, ext_used)
            except Exception:  # noqa: BLE001 - the report is built without it
                series_chart = None
        blob = build_trends_report(ins, location=location, units=units, source_name=filename,
                                   value_column=value_column, qa=qa, series_chart=series_chart, series=series)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not build the trends report: {exc}"}), 500
    ts = pd.to_datetime(result.table["Timestamp"], errors="coerce").dropna()
    start, end = (str(ts.min()), str(ts.max())) if len(ts) else ("", "")
    name = f"{ar.file_base(data.get('file_base') or filename)}_trends_{ar.period_tag(start, end)}.docx"
    s = load_ai_settings()
    saved = ar._save_copy(s.output_folder, name, blob) if ar._mode() == "local" else ""
    token = ar._store(blob, name)
    return jsonify({"reports": [{"token": token, "filename": name, "size": len(blob), "saved_to": saved, "kind": "docx"}],
                    "insights": ins, "questions": len(qa), "can_open": ar._can_open(),
                    "folder": str(s.output_folder) if (ar._mode() == "local" and s.output_folder) else ""})


@api_bp.post("/ask-report")
def ask_report():
    """Word document of the questions asked under "Ask AI about this analysis" and their answers,
    for the Open in Word / Save as... / Download / Print / Email buttons under the Ask box.
    JSON: the analyze payload + qa [{question, answer, source, model}], location, units, file_base.
    Named <source base>_questions_<YYYYMMDD>-<YYYYMMDD>.docx; served by /api/ai-report/file|open|print/<token>."""
    from app.routes import ai_report as ar
    from app.services.qa_report import build_qa_report
    data = request.get_json(force=True) or {}
    qa = []
    for x in (data.get("qa") or [])[:50]:
        if isinstance(x, dict) and str(x.get("question") or "").strip():
            qa.append({"question": str(x.get("question"))[:1000], "answer": str(x.get("answer") or "")[:8000],
                       "source": str(x.get("source") or "")[:20], "model": str(x.get("model") or "")[:60]})
    if not qa:
        return jsonify({"error": "Ask a question first."}), 400
    try:
        result, _, filename = _analysis_for_insights(data)
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400
    value_column = data.get("value_column", "Value")
    location = str(data.get("location") or "").strip()[:120] or value_column.split("[")[0].strip() or "Sensor"
    units = str(data.get("units") or "").strip()[:12]
    ts = pd.to_datetime(result.table["Timestamp"], errors="coerce").dropna()
    start, end = (str(ts.min()), str(ts.max())) if len(ts) else ("", "")
    try:
        blob = build_qa_report(qa, location=location, units=units, source_name=filename, value_column=value_column,
                               period=(start, end), series=(result.summary or {}).get("series") or [])
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not build the questions document: {exc}"}), 500
    name = f"{ar.file_base(data.get('file_base') or filename)}_questions_{ar.period_tag(start, end)}.docx"
    token = ar._store(blob, name)
    return jsonify({"reports": [{"token": token, "filename": name, "size": len(blob), "kind": "docx"}],
                    "questions": len(qa), "can_open": ar._can_open()})


@api_bp.post("/ask")
def ask_question():
    """'Ask AI about this analysis': the question is answered by OpenAI from the
    calculated facts only (results_facts + trend_insights + engine summary).
    JSON: the analyze payload + question, location, units."""
    from app.ai_settings import load_ai_settings
    from app.services.ask_ai import ask
    from app.services.results_facts import compute_facts
    from app.services.trend_insights import compact, compute_insights
    data = request.get_json(force=True) or {}
    question = str(data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Type a question first."}), 400
    try:
        result, ext_params, filename = _analysis_for_insights(data)
    except DataLoadError as exc:
        return jsonify({"error": str(exc)}), 400
    except (KeyError, ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 400
    units = str(data.get("units") or "")[:12]
    location = str(data.get("location") or "").strip()[:120] or data.get("value_column", "Sensor")
    facts = {"location": location, "units": units, "source": filename,
             "settings": {"baseline_method": ext_params.baseline_method, "window": ext_params.window, "k_e": ext_params.k_e},
             "engine_summary": _json_safe(result.summary)}
    try:
        f = compute_facts(_with_outside(result.table), location=location, units=units, source_name=filename)
        facts["facts"] = {k: f[k] for k in f if k not in ("source_name",)}
    except Exception:  # noqa: BLE001 - the trends below still answer most questions
        pass
    try:
        facts["trends"] = compact(compute_insights(result.table, units))
    except Exception:  # noqa: BLE001
        facts["trends"] = {"available": False}
    s = load_ai_settings()
    return jsonify(ask(question, _json_safe(facts), s.api_key, s.model, s.timeout_seconds))


def _json_safe(obj):
    """NaN / inf -> None, numpy numbers -> Python numbers (JSON cannot carry NaN)."""
    import math
    import numpy as np
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


# === 3D PNG of the chart explorer (View 3D / Full page 3D buttons) ===========
CHART3D_MAX_ROWS = 60000


@api_bp.post("/chart3d")
def chart_3d():
    """The readings the chart explorer shows (one view or one page) drawn as a
    3D PNG. JSON: rows [{Timestamp, Value, MovingAverage, UpperLimit,
    LowerLimit, State}], title, subtitle, value_label, footer,
    show {value, ma, limits, extremes}. Returns image/png."""
    from flask import Response
    from app.services import charts3d

    data = request.get_json(silent=True) or {}
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        return jsonify({"error": "No readings to draw - run an analysis first."}), 400
    if len(rows) > CHART3D_MAX_ROWS:
        return jsonify({"error": f"Too many readings for one 3D image ({len(rows):,}); "
                                 f"choose a smaller page (up to {CHART3D_MAX_ROWS:,})."}), 400
    keep = ("Timestamp", "Value", "MovingAverage", "UpperLimit", "LowerLimit", "State", "Outside")
    df = pd.DataFrame([{k: r.get(k) for k in keep} for r in rows if isinstance(r, dict)])
    outside = str(data.get("outside_label") or "")[:120]          # outside temperature: bright red line
    show = data.get("show") if isinstance(data.get("show"), dict) else {}
    show = {k: bool(show.get(k, True)) for k in ("value", "ma", "limits", "extremes")}
    txt = lambda k, n: str(data.get(k) or "")[:n]  # noqa: E731
    try:
        png = charts3d.explorer_chart(df, txt("title", 160) or "Extreme & Change Analysis", txt("subtitle", 240),
                                      txt("value_label", 80) or "Value", show, txt("footer", 200),
                                      outside_label=outside)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not draw the 3D chart: {exc}"}), 500
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


# === FULL RESET (Reset button) ===============================================
@api_bp.post("/reset")
def reset_session():
    """Forget this browser's work: delete its uploaded file (and nothing else).
    The page then reloads with every field back to its default."""
    data = request.get_json(silent=True) or {}
    removed = []
    path = _resolve_path(str(data.get("token") or ""))
    if path and path.is_file():
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            pass
        history_writer.forget(path)
    return jsonify({"reset": True, "removed": removed})
