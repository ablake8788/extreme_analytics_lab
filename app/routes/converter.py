"""
converter.py - the Utility tab's file converter (see services/file_converter.py).

  POST /api/converter/inspect    upload the source file or the template (form: file, role)
  POST /api/converter/sheet      the same file, another sheet
  POST /api/converter/suggest    a first mapping for source -> template
  POST /api/converter/preview    the first rows of the result
  POST /api/converter/convert    convert, save in the converter folder, keep a copy to download / use
  GET  /api/converter/file/<t>   download the result
  POST /api/converter/use        load the result into the Analysis tab (like Upload)
  GET  /api/converter/settings   the converter folder; whether another folder may be typed (PC only)
  GET  /api/converter/db         what the history database holds for the dropdowns (converter_db.reference)
  POST /api/converter/save_db    store a converted file in the history database (converter_db.save_file)

The history database is optional: with [history] enabled = false every step works without it.

Result folder: [converter] output_folder (APP_CONVERTER_FOLDER), default "converted" next to the app.
On the PC (mode = local) another folder can be typed; on the server only the converter folder is used.
"""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_file

from app.config import Config
from app.services import converter_db as cdb
from app.services import file_converter as fc

converter_bp = Blueprint("converter", __name__, url_prefix="/api/converter")
ALLOWED = (".xlsx", ".xlsm", ".csv")


def _mode() -> str:
    return current_app.config.get("APP_MODE", "local")


def default_folder() -> Path:
    from app.ai_settings import _base_dir, _resolve
    from app.server_settings import _read_ini, get_setting
    p = _resolve(get_setting("APP_CONVERTER_FOLDER", "converter", "output_folder", None, _read_ini()))
    return p or (_base_dir() / "converted")


def _path(token: str):
    if not token:
        return None
    safe = "".join(c for c in str(token) if c.isalnum() or c == ".")
    if safe != token or not safe.lower().endswith(ALLOWED):
        return None
    p = Config.UPLOAD_DIR / safe
    return p if p.exists() else None


def _need(data, key):
    p = _path(data.get(key, ""))
    if not p:
        raise fc.ConvertError("The file is no longer there - upload it again.")
    return p


@converter_bp.errorhandler(fc.ConvertError)
def _convert_error(exc):
    return jsonify({"error": str(exc)}), 400


@converter_bp.errorhandler(cdb.DbUnavailable)
def _db_error(exc):
    return jsonify({"error": str(exc)}), 503


@converter_bp.get("/settings")
def settings():
    return jsonify({"folder": str(default_folder()), "can_choose_folder": _mode() == "local"})


@converter_bp.get("/db")
def db():
    return jsonify(cdb.reference())


@converter_bp.post("/inspect")
def inspect():
    f = request.files.get("file")
    role = request.form.get("role", "source")
    if not f or not f.filename:
        return jsonify({"error": "Choose a file first."}), 400
    if not f.filename.lower().endswith(ALLOWED):
        return jsonify({"error": "Only .xlsx, .xlsm and .csv files can be converted."}), 400
    ext = ".csv" if f.filename.lower().endswith(".csv") else ".xlsx"
    Config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = Config.UPLOAD_DIR / f"{uuid.uuid4().hex}{ext}"
    f.save(str(path))
    try:
        info = fc.describe(path, None, with_lookups=(role == "template"))
    except fc.ConvertError:
        path.unlink(missing_ok=True)
        raise
    except Exception as exc:  # unreadable file
        path.unlink(missing_ok=True)
        return jsonify({"error": f"Could not read the file: {exc}"}), 400
    return jsonify(dict(info, token=path.name, filename=f.filename, role=role))


@converter_bp.post("/sheet")
def sheet():
    data = request.get_json(force=True) or {}
    p = _need(data, "token")
    return jsonify(dict(fc.describe(p, data.get("sheet"), with_lookups=data.get("role") == "template"),
                        token=p.name, role=data.get("role")))


@converter_bp.post("/suggest")
def suggest():
    data = request.get_json(force=True) or {}
    s, t = _need(data, "source_token"), _need(data, "template_token")
    src = fc.describe(s, data.get("source_sheet"))
    tpl = fc.describe(t, data.get("template_sheet"), with_lookups=True)
    mapping = fc.suggest_mapping(src, tpl, t)
    ref = cdb.reference()                          # what the history database knows (optional)
    mapping = cdb.fill_per_sensor(mapping, src, tpl, ref)
    mapping = cdb.suggest_outside(mapping, src, tpl, ref)
    return jsonify({"mapping": mapping, "db": {k: ref.get(k) for k in ("available", "message", "sensors", "sites",
                                                                       "outside")}})


def _run(data, limit=None):
    s, t = _need(data, "source_token"), _need(data, "template_token")
    mapping = cdb.prepare(data.get("mapping") or {}, s, data.get("source_sheet"))
    return t, fc.convert(s, t, mapping, data.get("source_sheet"), data.get("template_sheet"),
                         data.get("headers") or {}, data.get("units") or {}, limit)


@converter_bp.post("/preview")
def preview():
    data = request.get_json(force=True) or {}
    _, res = _run(data, limit=int(data.get("rows") or 15))
    return jsonify({"columns": res["columns"], "units": res["units"],
                    "rows": [[fc._show(v) for v in r] for r in res["rows"]], "source_rows": res["source_rows"]})


@converter_bp.post("/convert")
def convert():
    data = request.get_json(force=True) or {}
    tpl_path, res = _run(data)
    if not res["rows"]:
        raise fc.ConvertError("The source file has no rows to convert.")
    name = fc.safe_name(data.get("filename") or "converted.xlsx")
    folder = default_folder()
    typed = str(data.get("folder") or "").strip()
    if typed and _mode() == "local":
        folder = Path(typed).expanduser()
        if not folder.is_absolute():
            folder = default_folder() / folder
    target = folder / name
    if target.exists() and not data.get("overwrite"):
        return jsonify({"exists": True, "saved_to": str(target),
                        "error": f"{name} already exists in {folder} - tick Replace or change the name."}), 409
    try:
        fc.write_xlsx(res, target, tpl_path, copy_sheets=data.get("copy_sheets", True) is not False)
    except OSError as exc:
        return jsonify({"error": f"Could not save to {folder}: {exc.strerror or exc}"}), 400
    keep = Config.UPLOAD_DIR / f"{uuid.uuid4().hex}.xlsx"       # for Download and Open in Analysis
    shutil.copyfile(target, keep)
    missing = {k: v["missing"] for k, v in res["stats"].items() if v["missing"] and v["mode"] != "empty"}
    try:
        values = cdb.value_columns(keep)               # for "Save to history database"
    except Exception:
        values = []
    empty = [k for k, v in res["stats"].items() if v["mode"] == "empty"]
    return jsonify({"saved_to": str(target) if _mode() == "local" else name, "folder": str(folder) if _mode() == "local" else "",
                    "filename": name, "token": keep.name, "rows": len(res["rows"]), "size": target.stat().st_size,
                    "missing": missing, "empty_columns": empty, "stats": res["stats"], "value_columns": values})


@converter_bp.get("/file/<token>")
def file(token):
    p = _path(token)
    if not p:
        return jsonify({"error": "The result is no longer there - convert again."}), 404
    return send_file(str(p), as_attachment=True, download_name=fc.safe_name(request.args.get("name") or p.name))


@converter_bp.post("/use")
def use():
    """Opens the result on the Analysis tab, exactly like uploading it there."""
    from app.routes.api import upload_payload
    data = request.get_json(force=True) or {}
    p = _need(data, "token")
    copy = Config.UPLOAD_DIR / f"{uuid.uuid4().hex}.xlsx"
    shutil.copyfile(p, copy)
    payload, status = upload_payload(copy, fc.safe_name(data.get("filename") or "converted.xlsx"))
    return jsonify(payload), status


@converter_bp.post("/save_db")
def save_db():
    """Stores the converted file in the history database (sites, sensors with details, readings)."""
    data = request.get_json(force=True) or {}
    p = _need(data, "token")
    return jsonify(cdb.save_file(p, fc.safe_name(data.get("filename") or "converted.xlsx"), data.get("value_column")))
