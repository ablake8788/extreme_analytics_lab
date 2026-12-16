"""
converter_db.py - the File converter (Utility tab) and the report history database (PBI_Projects).

What the database already holds is used while converting, and the result can be stored in it:

  reference()       dropdown values and per-sensor details: Site, Timezone, Customer, Address,
                    Sensor location, Network Id, SensorCategory (ta.Site, ta.Sensor)
  fill_per_sensor() pre-fills missing template columns for SensorIDs the database knows
  outside_table()   the outside temperature saved with earlier readings (ta.RawReading), by site,
                    day and hour - used by the rule "Outside temp. from database"
  save_file()       stores a converted file: site and sensor (with their details), the file
                    (ta.SourceFile) and its readings (stg / ta.RawReading) - per SensorID

Reads go through history_reader._query, writes through history_writer (the same connection,
staging tables and load procedures as Save to history). Everything stays optional: with
[history] enabled = false the converter works without the database.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from app.services import file_converter as fc

log = logging.getLogger(__name__)

# template column (normalised) -> what the database calls it
FIELDS = {
    "site": "SiteName", "sitename": "SiteName",
    "timezone": "Timezone", "tz": "Timezone",
    "customer": "Customer", "customername": "Customer",
    "address": "Address",
    "sensorlocation": "SensorLocation", "location": "SensorLocation",
    "networkid": "NetworkId",
    "sensorcategory": "SensorCategory",
    "sensorid": "SensorExternalId",
}
DETAIL_FIELDS = ("SiteName", "Timezone", "Customer", "Address", "SensorLocation", "NetworkId", "SensorCategory")


class DbUnavailable(RuntimeError):
    """The history database is switched off or cannot be reached (the converter goes on without it)."""


def _query(sql: str, *params) -> list[dict]:
    from app.services import history_reader
    try:
        return history_reader._query(sql, *params)
    except history_reader.HistoryReadError as exc:
        raise DbUnavailable(str(exc)) from None
    except Exception as exc:  # driver / connection
        raise DbUnavailable(f"Could not read the history database: {exc}") from None


def field_for(column: str) -> str | None:
    return FIELDS.get(fc.norm(column))


def _has_v12() -> bool:
    rows = _query("SELECT COL_LENGTH('ta.Sensor', 'SensorExternalId') AS N")
    return bool(rows) and rows[0].get("N") is not None


# ------------------------------------------------------------------ reference data
def reference() -> dict:
    """{available, sensors, sites, choices: {field: [values]}, by_sensor: {sensorid lower: {field: value}},
    outside: [{site, first, last, days}]} - or {available: False, message}."""
    try:
        v12 = _has_v12()
        details = ("se.SensorExternalId, se.SensorCategory, se.SensorLocation, se.NetworkId, se.Customer, se.Address, "
                   if v12 else "")
        rows = _query("SELECT " + details + "si.SiteName, si.Timezone, se.ChannelName "
                      "FROM ta.Sensor AS se JOIN ta.Site AS si ON si.SiteId = se.SiteId ORDER BY si.SiteName, se.SensorId")
        outside = _query(
            "SELECT si.SiteName, MIN(rr.LocalDate) AS FirstDay, MAX(rr.LocalDate) AS LastDay, "
            "COUNT(DISTINCT rr.LocalDate) AS Days FROM ta.RawReading AS rr "
            "JOIN ta.Sensor AS se ON se.SensorId = rr.SensorId JOIN ta.Site AS si ON si.SiteId = se.SiteId "
            "WHERE rr.OutsideTemperature IS NOT NULL GROUP BY si.SiteName ORDER BY si.SiteName") if v12 else []
    except DbUnavailable as exc:
        return {"available": False, "message": str(exc)}
    choices: dict[str, list] = {f: [] for f in DETAIL_FIELDS + ("SensorExternalId",)}
    by_sensor: dict[str, dict] = {}
    for r in rows:
        for f in choices:
            v = r.get(f)
            if v not in (None, "") and v not in choices[f]:
                choices[f].append(v)
        sid = str(r.get("SensorExternalId") or "").strip()
        if sid:
            d = by_sensor.setdefault(sid.lower(), {})
            for f in DETAIL_FIELDS:
                if r.get(f) not in (None, "") and f not in d:
                    d[f] = r[f]
    return {"available": True, "v12": v12, "sensors": len(rows), "sites": len(choices["SiteName"]),
            "choices": choices, "by_sensor": by_sensor,
            "outside": [{"site": o["SiteName"], "first": str(o["FirstDay"]), "last": str(o["LastDay"]),
                         "days": int(o["Days"])} for o in outside]}


def fill_per_sensor(mapping: dict, src: dict, tpl: dict, ref: dict) -> dict:
    """Pre-fills template columns the database knows (Customer, Address, Sensor location, ...) per SensorID.
    Values that the template's own rows gave stay; the database fills what is still blank."""
    if not ref.get("available") or not ref.get("by_sensor"):
        return mapping
    key_col = next((c["name"] for c in src["columns"] if fc.norm(c["name"]) == "sensorid"), None)
    if not key_col:
        return mapping
    keys = next((c["choices"] for c in src["columns"] if c["name"] == key_col), [])
    known = [k for k in keys if str(k).strip().lower() in ref["by_sensor"]]
    if not known:
        return mapping
    for t in tpl["columns"]:
        f = field_for(t["name"])
        if f not in DETAIL_FIELDS:
            continue
        rule = mapping.get(t["name"]) or {"mode": "empty"}
        if rule["mode"] == "empty" or (rule["mode"] == "per_key" and rule.get("key") == key_col):
            values = dict(rule.get("values") or {}) if rule["mode"] == "per_key" else {}
            for k in keys:
                if not str(values.get(k) or "").strip():
                    values[k] = ref["by_sensor"].get(str(k).strip().lower(), {}).get(f, "")
            if any(str(v).strip() for v in values.values()):
                mapping[t["name"]] = {"mode": "per_key", "key": key_col, "values": values, "from_db": True}
    return mapping


def suggest_outside(mapping: dict, src: dict, tpl: dict, ref: dict) -> dict:
    """Outside temperature from the database when the template has no lookup sheet for it."""
    if not ref.get("available") or not ref.get("outside"):
        return mapping
    names = {c["name"]: c for c in src["columns"]}
    date_col = next((c for c in names if fc.norm(c) == "date"), None) \
        or next((c for c, d in names.items() if d["kind"] == "datetime"), None)
    time_col = next((c for c in names if fc.norm(c) == "time"), None)
    site_col = next((c for c in names if fc.norm(c) in ("site", "sitename")), None)
    if not date_col:
        return mapping
    db_sites = {o["site"].strip().lower() for o in ref["outside"]}
    if site_col and not ({str(v).strip().lower() for v in names[site_col]["choices"]} & db_sites):
        return mapping
    for t in tpl["columns"]:
        if "outside" in fc.norm(t["name"]) and (mapping.get(t["name"]) or {}).get("mode") in (None, "empty"):
            mapping[t["name"]] = {"mode": "db_outside", "site_column": site_col or "",
                                  "site": "" if site_col else ref["outside"][0]["site"],
                                  "date_column": date_col, "time_column": time_col or ""}
    return mapping


# ------------------------------------------------------------------ outside temperature
def outside_table(sites: list[str]) -> dict:
    """{(site lower, date, hour): °value} and {(site lower, date, None): day average} from ta.RawReading."""
    sites = [s for s in dict.fromkeys(str(s).strip() for s in sites if s not in (None, "")) if s][:50]
    if not sites:
        return {}
    marks = ", ".join(["?"] * len(sites))
    rows = _query(
        "SELECT si.SiteName, rr.LocalDate, DATEPART(HOUR, rr.LocalTime) AS H, "
        "AVG(CAST(rr.OutsideTemperature AS float)) AS T, COUNT(*) AS N "
        "FROM ta.RawReading AS rr JOIN ta.Sensor AS se ON se.SensorId = rr.SensorId "
        "JOIN ta.Site AS si ON si.SiteId = se.SiteId "
        f"WHERE rr.OutsideTemperature IS NOT NULL AND si.SiteName IN ({marks}) "
        "GROUP BY si.SiteName, rr.LocalDate, DATEPART(HOUR, rr.LocalTime)", *sites)
    table, day = {}, {}
    for r in rows:
        d = r["LocalDate"] if isinstance(r["LocalDate"], date) else fc.as_date(r["LocalDate"])
        site = str(r["SiteName"]).strip().lower()
        t = round(float(r["T"]), 2)
        table[(site, d, int(r["H"]))] = t
        s = day.setdefault((site, d, None), [0.0, 0])
        s[0] += float(r["T"]) * int(r["N"])
        s[1] += int(r["N"])
    for k, (total, n) in day.items():
        table[k] = round(total / n, 2)
    return table


def prepare(mapping: dict, source_path, source_sheet=None) -> dict:
    """Puts the database's outside temperature into every "db_outside" rule (as "_table")."""
    rules = {t: r for t, r in (mapping or {}).items() if isinstance(r, dict) and r.get("mode") == "db_outside"}
    if not rules:
        return mapping
    src = fc.read_file(source_path, source_sheet)
    out = dict(mapping)
    for t, r in rules.items():
        if r.get("site_column"):
            if r["site_column"] not in src["columns"]:
                raise fc.ConvertError(f"'{t}': the source file has no column '{r['site_column']}'.")
            j = src["columns"].index(r["site_column"])
            sites = sorted({str(row[j]).strip() for row in src["rows"] if row[j] not in (None, "")})
        else:
            sites = [r.get("site") or ""]
        try:
            table = outside_table(sites)
        except DbUnavailable as exc:
            raise fc.ConvertError(f"'{t}': {exc}") from None
        out[t] = dict(r, _table=table)
    return out


# ------------------------------------------------------------------ saving a converted file
def value_columns(path) -> list[str]:
    """The columns the app could analyse in the converted file (numbers, not time / outside temperature)."""
    from app.services.data_loader import is_reference_name, read_table
    df = read_table(str(path))
    skip = ("timestamp", "epoch", "datetime", "date", "time")
    out = []
    for c in df.columns:
        n = fc.norm(c)
        if any(n.startswith(s) for s in skip) or is_reference_name(c):
            continue
        if str(df[c].dtype).startswith(("float", "int")):
            out.append(str(c))
    return out


def save_file(path, filename: str, value_column: str | None = None) -> dict:
    """Stores the converted file in the history database: per SensorID (or per Site) its site and sensor
    with their details, the file and its readings incl. the outside temperature. A file already
    stored for a sensor is not stored again."""
    import pandas as pd
    from app.services import history_writer as hw
    from app.services.data_loader import group_combos, read_table
    settings = hw._settings()
    if not settings.enabled:
        raise DbUnavailable("The history database is switched off ([history] enabled = false).")
    path = Path(path)
    df = read_table(str(path))
    cols = value_columns(path)
    if not cols:
        raise fc.ConvertError("The converted file has no value column to store.")
    value_column = value_column if value_column in cols else cols[0]
    combos = group_combos(df) or [{"values": {}, "count": len(df)}]
    by_norm = {fc.norm(c): c for c in df.columns}
    site_col = by_norm.get("site") or by_norm.get("sitename")
    tz_col = by_norm.get("timezone")
    key_cols = [c for c in (by_norm.get("sensorid"), site_col) if c]
    # one stored sensor per SensorID (else per Site): the other group columns are details of it
    groups: dict[tuple, dict] = {}
    for c in combos:
        key = tuple(c["values"].get(k) for k in key_cols) if key_cols else ()
        g = groups.setdefault(key, {"filters": {k: c["values"].get(k) for k in key_cols if c["values"].get(k)},
                                    "count": 0})
        g["count"] += c["count"]
    try:
        cn = hw._connect(settings)
    except Exception as exc:
        raise DbUnavailable(f"Could not connect to the history database: {exc}") from None
    saved = []
    try:
        cur = cn.cursor()
        v12 = hw.schema_v12(cur)
        for key, g in groups.items():
            filters = g["filters"] or None
            mask = pd.Series(True, index=df.index)
            for k, v in (filters or {}).items():
                mask &= df[k].astype(str).str.strip() == str(v).strip()
            part = df[mask]
            site = str(part[site_col].dropna().astype(str).str.strip().iloc[0]) if site_col and len(part) else None
            tz = str(part[tz_col].dropna().astype(str).iloc[0]) if tz_col and part[tz_col].notna().any() else None
            meta = hw.sensor_meta(path, "", filters) if v12 else {}
            origin = {"type": "Upload", "filename": filename, "site_name": site, "timezone": tz}
            sensor = hw._sensor_id(cur, settings, value_column, origin, tz, meta, v12)
            sf, load = hw._source_file(cur, sensor, path, origin, "", {"columns": [str(c) for c in df.columns],
                                                                       "converted": True})
            loaded = 0
            if load:
                job = hw._Job(settings=settings, run_id=0, source_file_id=sf, load_raw=True, path=path, sheet="",
                              timestamp_column=None, value_column=value_column, table=pd.DataFrame(),
                              day_night=None, gaps=None, file_label=filename, filters=filters, v12=v12)
                rows = hw.raw_rows(job)
                hw._load_raw(cur, job)
                loaded = len(rows)
            cn.commit()
            saved.append({"site": site, "sensor": (filters or {}).get(by_norm.get("sensorid", ""), ""),
                          "sensor_row": sensor, "source_file": sf, "readings": loaded,
                          "status": "saved" if load else "already in the database"})
    except DbUnavailable:
        raise
    except fc.ConvertError:
        raise
    except Exception as exc:
        try:
            cn.rollback()
        except Exception:
            pass
        log.warning("Converter: saving to the history database failed: %s", exc)
        raise DbUnavailable(f"Saving to the history database failed: {hw._safe_msg(exc)}") from None
    finally:
        try:
            cn.close()
        except Exception:
            pass
    return {"value_column": value_column, "sensors": saved, "v12": v12}
