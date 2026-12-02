"""
source.py - "Live system" data source: metadata from ScyllaDB, readings from
InfluxDB. The loaded data is saved like an uploaded file, so everything after
step 1 (columns, parameters, Max time gap, analysis, reports, Reset) is the same.

  GET  /api/source/status                 configured? (no secrets)
  GET  /api/source/sites                  sites for the first dropdown
  GET  /api/source/points?site_id=...     points of a site
  POST /api/source/load                   {site_id, point_id, date_from, date_to} -> same answer as /api/upload
"""
from __future__ import annotations

import threading

import pandas as pd
from flask import Blueprint, current_app, jsonify, request

from app.config import Config
from app.services.data_loader import DataLoadError, column_names, read_table
from app.services.sources import (InfluxReadings, ScyllaMetadata, SourceError, build_export_frame,
                                  load_source_settings, write_upload)
from app.services.sources.builder import safe_name

source_bp = Blueprint("source", __name__, url_prefix="/api/source")

_stores_lock = threading.Lock()
_stores: dict = {}


def _get_stores():
    """(settings, metadata, readings). Tests put fakes in app.extensions['tal_sources']."""
    injected = current_app.extensions.get("tal_sources")
    if injected:
        return injected["settings"], injected["meta"], injected["readings"]
    s = load_source_settings()
    key = (tuple(s.scylla_hosts), s.scylla_port, s.scylla_keyspace, s.scylla_username,
           s.influx_url, s.influx_org, hash(s.influx_token), hash(s.scylla_password))
    with _stores_lock:
        if _stores.get("key") != key:
            for old in ("meta", "readings"):
                try:
                    _stores[old].close()
                except Exception:
                    pass
            _stores.clear()
            _stores.update(key=key, meta=ScyllaMetadata(s), readings=InfluxReadings(s))
        return s, _stores["meta"], _stores["readings"]


def _err(msg: str, code: int = 400):
    return jsonify({"error": msg}), code


@source_bp.get("/status")
def status():
    s, _, _ = _get_stores()
    return jsonify(s.public_status())


@source_bp.get("/sites")
def sites():
    try:
        _, meta, _ = _get_stores()
        rows = meta.list_sites()
    except SourceError as exc:
        return _err(str(exc), 502)
    return jsonify({"sites": [{"site_id": r["site_id"], "site_name": r.get("site_name") or r["site_id"],
                               "city": r.get("city") or "", "timezone": r.get("timezone") or ""} for r in rows]})


@source_bp.get("/points")
def points():
    site_id = (request.args.get("site_id") or "").strip()
    if not site_id:
        return _err("site_id is required.")
    try:
        _, meta, _ = _get_stores()
        rows = meta.list_points(site_id)
    except SourceError as exc:
        return _err(str(exc), 502)
    return jsonify({"points": [{"point_id": r["point_id"], "point_name": r.get("point_name") or r["point_id"],
                                "equipment": r.get("equipment") or "", "units": r.get("units") or "",
                                "quantity": r.get("quantity") or "", "interval_seconds": r.get("interval_seconds")}
                               for r in rows]})


def _local_range(date_from: str, date_to: str, tz: str):
    """Site-local dates (YYYY-MM-DD, To inclusive) -> UTC [start, stop)."""
    try:
        a = pd.Timestamp(date_from)
        b = pd.Timestamp(date_to)
    except (ValueError, TypeError):
        raise ValueError("Dates must look like 2025-08-01.")
    if len(str(date_to).strip()) <= 10:
        b = b + pd.Timedelta(days=1)          # To date is included
    if b <= a:
        raise ValueError("'To' must be on or after 'From'.")
    a = a.tz_localize(tz, nonexistent="shift_forward", ambiguous="NaT") if a.tzinfo is None else a
    b = b.tz_localize(tz, nonexistent="shift_forward", ambiguous="NaT") if b.tzinfo is None else b
    if pd.isna(a) or pd.isna(b):
        raise ValueError("That time falls in a daylight-saving change - pick another date.")
    return a.tz_convert("UTC").to_pydatetime(), b.tz_convert("UTC").to_pydatetime()


@source_bp.post("/load")
def load():
    data = request.get_json(silent=True) or {}
    site_id = str(data.get("site_id") or "").strip()
    point_id = str(data.get("point_id") or "").strip()
    if not site_id or not point_id:
        return _err("Choose a site and a point.")
    try:
        s, meta, readings = _get_stores()
        site = meta.get_site(site_id)
        point = meta.get_point(site_id, point_id)
        if not site or not point:
            return _err("That site or point is not in the metadata (ScyllaDB).", 404)
        tz = site.get("timezone") or "UTC"
        try:
            start, stop = _local_range(data.get("date_from") or "", data.get("date_to") or "", tz)
        except ValueError as exc:
            return _err(str(exc))
        if (stop - start).days > s.max_days:
            return _err(f"Choose at most {s.max_days} days.")
        rows = readings.read(point, start, stop)
    except SourceError as exc:
        return _err(str(exc), 502)
    if rows.empty:
        return _err(f"No readings for {point.get('point_name') or point_id} between "
                    f"{data.get('date_from')} and {data.get('date_to')}.", 404)

    frame = build_export_frame(site, point, rows)
    token = write_upload(frame, Config.UPLOAD_DIR)
    try:
        df = read_table(str(Config.UPLOAD_DIR / token))
        columns = column_names(df)
    except DataLoadError as exc:
        return _err(str(exc))
    label = f"{site.get('site_name') or site_id} - {point.get('point_name') or point_id}"
    from app.services import history_writer
    history_writer.remember(Config.UPLOAD_DIR / token, type="Live", columns=columns,
                            filename=f"{safe_name(label)} {data.get('date_from')} to {data.get('date_to')} (live).csv",
                            site_id=site_id, site_name=site.get("site_name") or site_id, timezone=tz,
                            point_id=point_id, point_name=point.get("point_name") or point_id,
                            units=point.get("units") or "", equipment=point.get("equipment") or "",
                            quantity=point.get("quantity") or "", date_from=data.get("date_from"),
                            date_to=data.get("date_to"), first=str(rows["time"].iloc[0]),
                            last=str(rows["time"].iloc[-1]))
    return jsonify({
        "token": token,
        "filename": f"{safe_name(label)} {data.get('date_from')} to {data.get('date_to')} (live)",
        "sheets": [],
        "columns": columns,
        "row_count": len(df),
        "source": {"site_id": site_id, "site_name": site.get("site_name") or site_id, "point_id": point_id,
                   "point_name": point.get("point_name") or point_id, "units": point.get("units") or "",
                   "timezone": tz, "first": str(rows["time"].iloc[0]), "last": str(rows["time"].iloc[-1])},
    })
