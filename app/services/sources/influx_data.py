"""
influx_data.py - reads the readings of one point from InfluxDB (2.x / Cloud,
or 1.8+ through its 2.x compatibility API).

Read-only. Layout: upstream/influx_schema.md. Raw readings are returned (no
aggregation), so the analysis sees what the sensor recorded - the same as an
export file. Long ranges are read in chunks (default 31 days).
"""
from __future__ import annotations

import warnings
from datetime import datetime, timedelta, timezone

import pandas as pd

from .errors import SourceError


def _flux_str(value: str) -> str:
    """A Flux string literal (escapes backslash and double quote)."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rfc3339(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_flux(bucket: str, measurement: str, field: str, point_id: str,
               start: datetime, stop: datetime, day_night_tag: str = "day_night") -> str:
    return "\n".join([
        f"from(bucket: {_flux_str(bucket)})",
        f"  |> range(start: {_rfc3339(start)}, stop: {_rfc3339(stop)})",
        f"  |> filter(fn: (r) => r._measurement == {_flux_str(measurement)})",
        f"  |> filter(fn: (r) => r.point_id == {_flux_str(point_id)})",
        f"  |> filter(fn: (r) => r._field == {_flux_str(field)})",
        f'  |> keep(columns: ["_time", "_value", {_flux_str(day_night_tag)}])',
        '  |> sort(columns: ["_time"])',
    ])


def chunks(start: datetime, stop: datetime, days: int):
    t = start
    while t < stop:
        nxt = min(stop, t + timedelta(days=days))
        yield t, nxt
        t = nxt


class InfluxReadings:
    def __init__(self, settings):
        self.s = settings
        self._client = None

    def _connect(self):
        if self._client is not None:
            return self._client
        if not self.s.influx_configured:
            raise SourceError("InfluxDB is not configured: add [influx] url and token to config.local.ini.")
        try:
            from influxdb_client import InfluxDBClient
            from influxdb_client.client.warnings import MissingPivotFunction
            warnings.simplefilter("ignore", MissingPivotFunction)   # one field per query: no pivot needed
        except ImportError as exc:  # pragma: no cover - depends on the install
            raise SourceError("The InfluxDB client is not installed: pip install influxdb-client") from exc
        self._client = InfluxDBClient(url=self.s.influx_url, token=self.s.influx_token, org=self._org(),
                                      timeout=self.s.influx_timeout_seconds * 1000, verify_ssl=self.s.influx_verify_ssl)
        return self._client

    def _org(self) -> str:
        return self.s.influx_org or "-"          # "-" = InfluxDB 1.8 compatibility API

    def close(self):
        if self._client is not None:
            self._client.close()
            self._client = None

    def ping(self) -> bool:
        try:
            return bool(self._connect().ping())
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError(f"Could not reach InfluxDB ({exc.__class__.__name__}).") from exc

    def _run(self, flux: str) -> pd.DataFrame:
        try:
            out = self._connect().query_api().query_data_frame(query=flux, org=self._org())
        except SourceError:
            raise
        except Exception as exc:
            msg = str(exc).split("\n")[0][:200]
            raise SourceError(f"InfluxDB query failed ({exc.__class__.__name__}): {msg}") from exc
        if isinstance(out, list):
            out = pd.concat([d for d in out if len(d)], ignore_index=True) if any(len(d) for d in out) else pd.DataFrame()
        return out

    def read(self, point: dict, start: datetime, stop: datetime) -> pd.DataFrame:
        """Readings of one point between start (incl.) and stop (excl.), both UTC.
        Returns columns: time (UTC, tz-aware), value (float), day_night (text or None)."""
        bucket = point.get("influx_bucket") or self.s.influx_bucket
        measurement = point.get("influx_measurement") or self.s.influx_measurement
        field = point.get("influx_field") or self.s.influx_field
        tag = self.s.influx_day_night_tag
        parts, total = [], 0
        for a, b in chunks(start, stop, self.s.chunk_days):
            df = self._run(build_flux(bucket, measurement, field, point["point_id"], a, b, tag))
            if df is None or df.empty:
                continue
            total += len(df)
            if total > self.s.max_rows:
                raise SourceError(f"More than {self.s.max_rows:,} readings in this range - choose a shorter date range.")
            parts.append(df)
        if not parts:
            return pd.DataFrame(columns=["time", "value", "day_night"])
        df = pd.concat(parts, ignore_index=True)
        out = pd.DataFrame({
            "time": pd.to_datetime(df["_time"], utc=True),
            "value": pd.to_numeric(df["_value"], errors="coerce"),
            "day_night": df[tag] if tag in df.columns else None,
        })
        out = out.dropna(subset=["time", "value"]).sort_values("time", kind="stable")
        return out.drop_duplicates(subset=["time"], keep="last").reset_index(drop=True)
