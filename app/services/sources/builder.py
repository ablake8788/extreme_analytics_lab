"""
builder.py - turns metadata (ScyllaDB) + readings (InfluxDB) into exactly the
layout of an export file, so the rest of the app treats it like an upload:

  Date       | Time     | Timezone         | Timestamp (UTC) | Day/Night | AHU 1 (channel 0)
  MM/DD/YYYY | hh:mm:ss |                  | seconds         |           | Fahrenheit      <- units row
  08/01/2025 | 11:29:27 | America/New_York | 1754062167      | Day       | 73.2236
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

import pandas as pd

from .errors import SourceError


_EPOCH = pd.Timestamp("1970-01-01", tz="UTC")


def epoch_seconds(times: pd.Series) -> pd.Series:
    """UTC seconds, whatever the datetime resolution (ns, us, s)."""
    return ((pd.to_datetime(times, utc=True) - _EPOCH) // pd.Timedelta(seconds=1)).astype("int64")


def value_column(point: dict) -> str:
    name = (point.get("point_name") or point.get("point_id") or "Value").strip()
    return name if name not in ("Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night") else name + " (value)"


def build_export_frame(site: dict, point: dict, readings: pd.DataFrame) -> pd.DataFrame:
    tz = (site or {}).get("timezone") or "UTC"
    try:
        local = readings["time"].dt.tz_convert(tz)
    except Exception as exc:
        raise SourceError(f"Unknown time zone '{tz}' for site {site.get('site_id')}.") from exc
    vcol = value_column(point)
    data = {
        "Date": local.dt.strftime("%m/%d/%Y"),
        "Time": local.dt.strftime("%H:%M:%S"),
        "Timezone": tz,
        "Timestamp (UTC)": epoch_seconds(readings["time"]),
    }
    has_dn = "day_night" in readings and readings["day_night"].notna().any()
    if has_dn:
        data["Day/Night"] = readings["day_night"].fillna("")
    data[vcol] = readings["value"].astype(float)
    df = pd.DataFrame(data)
    units = {"Date": "MM/DD/YYYY", "Time": "hh:mm:ss", "Timezone": "", "Timestamp (UTC)": "seconds",
             "Day/Night": "", vcol: (point.get("units") or "")}
    units_row = pd.DataFrame([{c: units.get(c, "") for c in df.columns}])
    return pd.concat([units_row, df.astype(object)], ignore_index=True)


def safe_name(text: str, limit: int = 60) -> str:
    return re.sub(r"[^A-Za-z0-9._ ()-]+", "_", text or "").strip()[:limit] or "live"


def write_upload(frame: pd.DataFrame, upload_dir: Path) -> str:
    """Saves the frame like an uploaded CSV; returns the upload token (<hex>.csv)."""
    upload_dir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex + ".csv"
    frame.to_csv(upload_dir / token, index=False, encoding="utf-8")
    return token
