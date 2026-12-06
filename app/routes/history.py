"""
history.py - "Save to history" on demand (report history database, SQL Server).

  GET  /api/history/status         {"enabled", "auto_save"} - shows / hides the buttons
  POST /api/history/save-analysis  the same JSON as /api/analyze -> {"history": {"run_id", "status"}}
  POST /api/history/save-report    {"token": <report token>, "run_id": N} -> {"history": {"report_ids"}}

  History tab (read only):
  GET  /api/history/filters         sites, sensors, run-date choices
  GET  /api/history/runs            ?period=30d|today|7d|month|lastmonth|year|all|custom&from=&to=&site=&sensor=&sensor_id=
  GET  /api/history/runs/<id>/periods   the months of data in a run
  POST /api/history/summary-chart       {"run_ids", "start", "end"} -> one chart with every run (sensor)
  POST /api/history/runs/<id>/report    {"start", "end", "location", "units"} -> chart, Markdown,
                                         and Word / Excel files (tokens, like Generate report & chart)

[history] enabled = true turns the history on; auto_save = true saves every
analysis / report without clicking (default false: only on demand).
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request, session

from app.services import history_writer

history_bp = Blueprint("history", __name__, url_prefix="/api/history")


@history_bp.get("/status")
def status():
    try:
        s = history_writer._settings()
        return jsonify({"enabled": bool(s.enabled), "auto_save": bool(s.auto_save)})
    except Exception as exc:
        return jsonify({"enabled": False, "auto_save": False, "error": str(exc)[:200]})


@history_bp.post("/save-analysis")
def save_analysis():
    """Runs the analysis again with exactly the shown parameters and saves it.
    "All sites" (files with several sites / sensors): one run per site, each with that site's
    own analysis, so the History tab has one run - and one chart - per sensor."""
    from app.routes import api
    from app.services import data_loader as dl
    data = request.get_json(force=True) or {}
    if not history_writer.is_enabled():
        return jsonify({"error": "The history database is switched off ([history] enabled = false)."}), 400
    filters = data.get("filters") if isinstance(data.get("filters"), dict) else {}
    if dl.ALL in filters.values():
        path = api._resolve_path(data.get("token", ""))
        if not path:
            return jsonify({"error": "Unknown or expired upload. Please upload the file again."}), 400
        sheet = data.get("sheet") or ""
        df = dl.read_sheet(str(path), sheet) if sheet else dl.read_table(str(path))
        fixed = {k: v for k, v in filters.items() if v not in (dl.ALL, None, "")}
        combos = [c["values"] for c in dl.group_combos(df) if all(c["values"].get(k) == str(v) for k, v in fixed.items())]
        if len(combos) > 1:
            runs, errors = [], []
            for combo in combos:
                one = dict(data, filters=dict(combo))
                hist, status = _save_one(one)
                label = " - ".join(str(v) for k, v in combo.items() if dl._norm(k) in dl.PRIMARY_NAMES + dl.PICK_ID_NAMES[:1]) \
                    or " - ".join(str(v) for v in combo.values())
                if hist.get("run_id"):
                    runs.append({"run_id": hist["run_id"], "status": hist.get("status"), "label": label})
                else:
                    errors.append(f"{label}: {hist.get('error') or 'not saved'}")
            if not runs:
                return jsonify({"error": "Not saved: " + "; ".join(errors)}), 502
            return jsonify({"history": {"run_id": runs[0]["run_id"], "run_ids": [r["run_id"] for r in runs],
                                        "runs": runs, "status": runs[0]["status"], "errors": errors}})
    hist, status = _save_one(data)
    if status != 200:
        return jsonify(hist), status
    return jsonify({"history": hist})


def _save_one(data: dict):
    """One run: (history dict, 200) or ({"error": ...}, http status)."""
    from app.routes import api
    from app.routes.api import run_analysis
    from app.services.data_loader import DataLoadError, last_extras, last_meta
    try:
        timestamps, values, ext_params, chg_params, weights, _ = api._load_series_and_params(data)
        result = run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=api._gap_times())
    except DataLoadError as exc:
        return {"error": str(exc)}, 400
    except (KeyError, ValueError, TypeError) as exc:
        return {"error": f"Invalid parameters: {exc}"}, 400
    gaps, _ = api._gaps_payload(timestamps, values, result, ext_params)
    ctx = (last_meta() or {}).get("context") or {}
    tz_col = next((c for c in ctx if str(c).strip().lower() in ("timezone", "time zone", "tz")), None)
    tz = next((str(v) for v in (ctx.get(tz_col) or []) if v), None) if tz_col else None
    path = api._resolve_path(data.get("token", ""))
    hist = history_writer.save_analysis(path, data, result, ext_params, chg_params, weights, gaps=gaps,
                                        extras=last_extras(), user=session.get("tal_user"), timezone=tz,
                                        on_demand=True)
    if not hist or hist.get("error"):
        return {"error": "Not saved: " + ((hist or {}).get("error") or "history is off")}, 502
    return hist, 200


@history_bp.post("/save-report")
def save_report():
    from app.ai_settings import load_ai_settings
    from app.routes.ai_report import read_reference_text, report_for_history
    data = request.get_json(force=True) or {}
    found = report_for_history(str(data.get("token") or ""))
    if not found:
        return jsonify({"error": "This report is no longer available. Generate it again."}), 404
    name, content, snap = found
    if snap.get("scope") == "file":
        return jsonify({"error": "A report made from a saved results file is not linked to an analysis, "
                                 "so it cannot be saved to the history."}), 400
    s = load_ai_settings()
    hist = history_writer.save_reports(
        data.get("run_id"), [(name, content)], snap.get("facts") or {}, snap.get("text") or {},
        snap.get("location") or "", snap.get("units") or "", scope=snap.get("scope") or "all",
        reference_path=s.reference_document, reference_text=read_reference_text(s.reference_document),
        user=session.get("tal_user"), on_demand=True)
    if not hist or hist.get("error"):
        return jsonify({"error": "Not saved: " + ((hist or {}).get("error") or "history is off or no run")}), 502
    return jsonify({"history": hist})


# ------------------------------------------------------------------ History tab (read only)
def _read_error(exc):
    from app.services.history_db import HistoryDbError
    from app.services.history_reader import HistoryReadError
    if isinstance(exc, (HistoryReadError, HistoryDbError)):
        return jsonify({"error": str(exc)}), 400
    return jsonify({"error": "Could not read the history database: " + str(exc)[:300]}), 502


@history_bp.get("/filters")
def filters():
    from app.services import history_reader as hr
    try:
        return jsonify(hr.filters())
    except Exception as exc:
        return _read_error(exc)


@history_bp.get("/runs")
def runs():
    from app.services import history_reader as hr
    a = request.args
    try:
        first, last = hr.period_range(a.get("period") or "30d", a.get("from"), a.get("to"))
        rows = hr.list_runs(first, last, a.get("site") or None, a.get("sensor") or None, a.get("sensor_id") or None)
    except Exception as exc:
        return _read_error(exc)
    return jsonify({"runs": rows, "from": first.isoformat() if first else None,
                    "to": last.isoformat() if last else None, "limit": hr.MAX_RUNS})


@history_bp.get("/runs/<int:run_id>/periods")
def run_periods(run_id: int):
    from app.services import history_reader as hr
    try:
        return jsonify(hr.run_periods(run_id))
    except Exception as exc:
        return _read_error(exc)


@history_bp.post("/runs/<int:run_id>/report")
def run_report(run_id: int):
    """The Generate report & chart result for a saved run (whole run or one period),
    plus Word and Excel files served like the other reports (/api/ai-report/file|open|print/<token>)."""
    import base64

    from app.ai_settings import load_ai_settings
    from app.routes import ai_report as ar
    from app.services import history_reader as hr
    from app.services.stat_report_files import build_docx, build_xlsx

    data = request.get_json(force=True, silent=True) or {}
    try:
        start, end = hr._day(data.get("start")), hr._day(data.get("end"))
        try:
            color_index = int(data.get("color_index") or 0)
        except (TypeError, ValueError):
            color_index = 0
        rep = hr.build_report(run_id, start, end, color_index)
    except Exception as exc:
        return _read_error(exc)
    run = rep["run"]
    location = str(data.get("location") or "").strip()[:120] or " - ".join(
        x for x in (run.get("site"), run.get("sensor")) if x) or "Sensor"
    units = str(data.get("units") or run.get("units") or "").strip()[:12]
    heading = f"{location} - Statistical report" + (f" ({units})" if units else "")
    try:
        files = [(rep["base_name"] + ".docx", build_docx(rep["markdown"], rep["chart_png"], heading)),
                 (rep["base_name"] + ".xlsx", build_xlsx(rep["markdown"], rep["chart_png"], rep["table"], True, heading))]
    except Exception as exc:
        return jsonify({"error": f"Could not build the report files: {exc}"}), 500
    s = load_ai_settings()
    facts = {"period_start": rep["first"], "period_end": rep["last"], "location": location, "units": units,
             "report_type": "statistical", "value_column": run.get("value_column"), "source_file": run.get("file"),
             "history_run_id": run["id"], **rep["summary"]}
    text = {"content": None, "source": "built-in", "model": "", "removed_sentences": [],
            "note": f"Statistical report rebuilt from history run #{run['id']}"}
    reports = []
    for name, blob in files:
        token = ar._store(blob, name)
        ar._keep_snapshot(token, facts, text, location, units, "all")
        reports.append({"token": token, "filename": name, "size": len(blob), "kind": name.rsplit(".", 1)[-1]})
    rows = None
    if data.get("include_rows"):        # the readings for the interactive chart (same as the Analysis tab)
        from app.routes.api import _fast_records
        keep = ["Timestamp", "Value", "MovingAverage", "RollingStdDev", "UpperLimit", "LowerLimit", "ZScore",
                "ExtremeFlag", "ExtremeDirection", "State", "PersistenceCount", "ROC", "ROC_ZScore",
                "AbnormalChangeFlag", "MaterialChangeFlag", "MaterialityScore", "Day/Night"]
        t = rep["table"]
        t_rows = t[[c for c in keep if c in t.columns]].copy()
        ref = t.attrs.get("reference") or {}
        if ref.get("label") and len(ref.get("values") or []) == len(t_rows):   # outside temperature: red line
            t_rows[ref["label"]] = ref["values"]
        rows = _fast_records(t_rows)
    return jsonify({
        "rows": rows,
        "run": run, "summary": rep["summary"], "first": rep["first"], "last": rep["last"],
        "chart_png_base64": base64.b64encode(rep["chart_png"]).decode("ascii"),
        "markdown": rep["markdown"], "file_base": rep["file_base"], "period": rep["period"],
        "base_name": rep["base_name"], "reports": reports, "can_open": ar._can_open(),
        "folder": str(s.output_folder) if (ar._mode() == "local" and s.output_folder) else "",
    })


@history_bp.post("/summary-chart")
def summary_chart():
    """One chart with the readings of several runs (e.g. the sensors saved together from one file)."""
    import base64

    from app.services import history_reader as hr
    data = request.get_json(force=True, silent=True) or {}
    try:
        ids = [int(x) for x in (data.get("run_ids") or [])]
        out = hr.summary_chart(ids, hr._day(data.get("start")), hr._day(data.get("end")), bool(data.get("include_rows")))
    except (TypeError, ValueError):
        return jsonify({"error": "run_ids must be run numbers."}), 400
    except Exception as exc:
        return _read_error(exc)
    return jsonify({"chart_png_base64": base64.b64encode(out["chart_png"]).decode("ascii"),
                    "runs": out["runs"], "first": out["first"], "last": out["last"],
                    "value_column": out.get("value_column"), "rows": out.get("rows"), "series": out.get("series")})
