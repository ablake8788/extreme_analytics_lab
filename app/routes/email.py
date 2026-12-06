"""
email.py - email a generated file to people on the [email] recipients list.

  GET  /api/email/status      configured? recipients (names + addresses), size limit
  POST /api/email/send        JSON {token, recipients:[address, ...], cc:[address, ...], note}
                              a report kept by the server (AI, statistical, due diligence,
                              evaluation, trends) - by its Open / Save as token
  POST /api/email/send-file   form: file, recipients (JSON list), cc (JSON list), note
                              a file made in the browser (chart PNG, Excel export, ...)
"""
from __future__ import annotations

import json
import re

from flask import Blueprint, jsonify, request

from app.services.emailer import EmailError, default_body, load_email_settings, pick_to_cc, send

email_bp = Blueprint("email", __name__, url_prefix="/api/email")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ ()-]+")


@email_bp.get("/status")
def status():
    return jsonify(load_email_settings().public_status())


def _subject(filename: str) -> str:
    return filename.rsplit(".", 1)[0].replace("_", " ")


def _send(filename: str, data: bytes, wanted, note: str, cc_wanted=None):
    s = load_email_settings()
    try:
        to, cc = pick_to_cc(s, wanted, cc_wanted)
        mid = send(s, to, _subject(filename), default_body(filename, note), [(filename, data)], cc=cc)
    except EmailError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sent": True, "to": [r.label() for r in to], "cc": [r.label() for r in cc],
                    "filename": filename, "message_id": mid})


def _list(value) -> list:
    if isinstance(value, list):
        return value
    try:
        v = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return v if isinstance(v, list) else []


@email_bp.post("/send")
def send_report():
    from app.routes import ai_report as ar
    data = request.get_json(force=True, silent=True) or {}
    token = str(data.get("token") or "")
    path = ar._report_path(token)
    if not path:
        return jsonify({"error": "This report is no longer available. Generate it again."}), 404
    return _send(ar._display_name(path), path.read_bytes(), _list(data.get("recipients")), str(data.get("note") or "")[:2000],
                 _list(data.get("cc")))


@email_bp.post("/send-file")
def send_file():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "No file was sent."}), 400
    name = _SAFE_NAME.sub("_", f.filename or "file").strip(" .")[:150] or "file"
    return _send(name, f.read(), _list(request.form.get("recipients")), str(request.form.get("note") or "")[:2000],
                 _list(request.form.get("cc")))
