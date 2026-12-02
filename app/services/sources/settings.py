"""
settings.py - connection settings for the upstream systems, read like the rest
of the app (later wins):  config.ini -> config.local.ini -> environment variables

  Setting                    ini section / key            Environment variable
  -------------------------  ---------------------------  --------------------
  InfluxDB URL               [influx] url                 INFLUX_URL
  InfluxDB organization      [influx] org                 INFLUX_ORG
  InfluxDB token (PRIVATE)   [influx] token   LOCAL ONLY  INFLUX_TOKEN
  Default bucket             [influx] bucket              INFLUX_BUCKET
  Default measurement        [influx] measurement         INFLUX_MEASUREMENT
  Default field              [influx] field               INFLUX_FIELD
  Day/Night tag              [influx] day_night_tag       -
  Verify TLS certificate     [influx] verify_ssl          -
  Query timeout (seconds)    [influx] timeout_seconds     -

  ScyllaDB hosts (comma)     [scylla] hosts               SCYLLA_HOSTS
  ScyllaDB port              [scylla] port                SCYLLA_PORT
  Keyspace                   [scylla] keyspace            SCYLLA_KEYSPACE
  User (read-only role)      [scylla] username            SCYLLA_USERNAME
  Password (PRIVATE)         [scylla] password LOCAL ONLY SCYLLA_PASSWORD
  Use TLS                    [scylla] tls                 -
  CA certificate file        [scylla] ca_file             -
  Sites / points tables      [scylla] sites_table, points_table

  Limits                     [source] max_days, max_rows, chunk_days

Tokens and passwords are never sent to the browser.
InfluxDB 1.8+: url = http://host:8086, token = user:password, org = -,
bucket = database/retention_policy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.server_settings import _read_ini, get_setting

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,47}$")


def _ident(value: str, default: str) -> str:
    """Table / keyspace / tag names go into queries, so only plain identifiers are allowed."""
    value = (value or "").strip()
    return value if _IDENT.match(value) else default


def _bool(value, default: bool) -> bool:
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class SourceSettings:
    influx_url: str = ""
    influx_org: str = ""
    influx_token: str = ""
    influx_bucket: str = "building_data"
    influx_measurement: str = "sensor_reading"
    influx_field: str = "value"
    influx_day_night_tag: str = "day_night"
    influx_verify_ssl: bool = True
    influx_timeout_seconds: int = 60

    scylla_hosts: list = field(default_factory=list)
    scylla_port: int = 9042
    scylla_keyspace: str = "titanium_meta"
    scylla_username: str = ""
    scylla_password: str = ""
    scylla_tls: bool = False
    scylla_ca_file: str = ""
    sites_table: str = "sites"
    points_table: str = "points"

    max_days: int = 731
    max_rows: int = 500_000
    chunk_days: int = 31

    @property
    def influx_configured(self) -> bool:
        return bool(self.influx_url and self.influx_token)

    @property
    def scylla_configured(self) -> bool:
        return bool(self.scylla_hosts)

    @property
    def configured(self) -> bool:
        return self.influx_configured and self.scylla_configured

    def public_status(self) -> dict:
        """What the page may know - no hosts, users, tokens or passwords."""
        missing = []
        if not self.scylla_configured:
            missing.append("[scylla] hosts")
        if not self.influx_url:
            missing.append("[influx] url")
        if not self.influx_token:
            missing.append("[influx] token")
        return {
            "configured": self.configured,
            "influx_configured": self.influx_configured,
            "scylla_configured": self.scylla_configured,
            "missing": missing,
            "max_days": self.max_days,
        }


def load_source_settings() -> SourceSettings:
    ini = _read_ini()

    def get(env, section, key, default=None):
        return get_setting(env, section, key, default, ini)

    hosts = get("SCYLLA_HOSTS", "scylla", "hosts", "") or ""
    return SourceSettings(
        influx_url=(get("INFLUX_URL", "influx", "url", "") or "").rstrip("/"),
        influx_org=get("INFLUX_ORG", "influx", "org", "") or "",
        influx_token=get("INFLUX_TOKEN", "influx", "token", "") or "",
        influx_bucket=get("INFLUX_BUCKET", "influx", "bucket", "building_data"),
        influx_measurement=get("INFLUX_MEASUREMENT", "influx", "measurement", "sensor_reading"),
        influx_field=get("INFLUX_FIELD", "influx", "field", "value"),
        influx_day_night_tag=_ident(get(None, "influx", "day_night_tag", "day_night"), "day_night"),
        influx_verify_ssl=_bool(get(None, "influx", "verify_ssl", None), True),
        influx_timeout_seconds=_int(get(None, "influx", "timeout_seconds", 60), 60),
        scylla_hosts=[h.strip() for h in hosts.split(",") if h.strip()],
        scylla_port=_int(get("SCYLLA_PORT", "scylla", "port", 9042), 9042),
        scylla_keyspace=_ident(get("SCYLLA_KEYSPACE", "scylla", "keyspace", "titanium_meta"), "titanium_meta"),
        scylla_username=get("SCYLLA_USERNAME", "scylla", "username", "") or "",
        scylla_password=get("SCYLLA_PASSWORD", "scylla", "password", "") or "",
        scylla_tls=_bool(get(None, "scylla", "tls", None), False),
        scylla_ca_file=get(None, "scylla", "ca_file", "") or "",
        sites_table=_ident(get(None, "scylla", "sites_table", "sites"), "sites"),
        points_table=_ident(get(None, "scylla", "points_table", "points"), "points"),
        max_days=max(1, _int(get(None, "source", "max_days", 731), 731)),
        max_rows=max(1000, _int(get(None, "source", "max_rows", 500_000), 500_000)),
        chunk_days=max(1, _int(get(None, "source", "chunk_days", 31), 31)),
    )
