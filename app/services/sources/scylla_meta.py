"""
scylla_meta.py - reads the point metadata (sites, points) from ScyllaDB.

Read-only: the app only runs SELECT. Table layout: upstream/scylla_schema.cql.
Uses the ScyllaDB Python driver (pip install scylla-driver, imported as
`cassandra`). Results are cached for a few minutes - metadata changes rarely.
"""
from __future__ import annotations

import ssl
import threading
import time

from .errors import SourceError

CACHE_SECONDS = 300

SITE_COLUMNS = ("site_id", "site_name", "customer", "city", "timezone", "active")
POINT_COLUMNS = ("site_id", "point_id", "equipment", "channel", "point_name", "quantity", "units",
                 "influx_bucket", "influx_measurement", "influx_field", "interval_seconds", "active")


class ScyllaMetadata:
    def __init__(self, settings):
        self.s = settings
        self._session = None
        self._cluster = None
        self._lock = threading.Lock()
        self._cache: dict = {}

    # ------------------------------------------------------------ connection
    def _connect(self):
        if self._session is not None:
            return self._session
        with self._lock:
            if self._session is not None:
                return self._session
            if not self.s.scylla_configured:
                raise SourceError("ScyllaDB is not configured: add [scylla] hosts to config.local.ini.")
            try:
                from cassandra.auth import PlainTextAuthProvider
                from cassandra.cluster import Cluster
                from cassandra.query import dict_factory
            except ImportError as exc:  # pragma: no cover - depends on the install
                raise SourceError("The ScyllaDB driver is not installed: pip install scylla-driver") from exc
            kwargs = {"contact_points": self.s.scylla_hosts, "port": self.s.scylla_port, "connect_timeout": 10}
            if self.s.scylla_username:
                kwargs["auth_provider"] = PlainTextAuthProvider(self.s.scylla_username, self.s.scylla_password)
            if self.s.scylla_tls:
                ctx = ssl.create_default_context(cafile=self.s.scylla_ca_file or None)
                kwargs["ssl_context"] = ctx
            try:
                cluster = Cluster(**kwargs)
                session = cluster.connect(self.s.scylla_keyspace)
            except Exception as exc:
                raise SourceError(f"Could not connect to ScyllaDB ({exc.__class__.__name__}). "
                                  "Check hosts, port 9042, user / password and the network path.") from exc
            session.row_factory = dict_factory
            session.default_timeout = 20
            self._cluster, self._session = cluster, session
            return session

    def close(self):
        if self._cluster is not None:
            try:
                self._cluster.shutdown()
            finally:
                self._cluster = self._session = None

    def _query(self, cql: str, params=()):
        key = (cql, tuple(params))
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
        try:
            rows = [dict(r) for r in self._connect().execute(cql, params)]
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError(f"ScyllaDB query failed ({exc.__class__.__name__}): {exc}") from exc
        self._cache[key] = (time.time(), rows)
        return rows

    # ------------------------------------------------------------ queries
    def ping(self) -> bool:
        self._query("SELECT release_version FROM system.local")
        return True

    def list_sites(self) -> list[dict]:
        rows = self._query(f"SELECT {', '.join(SITE_COLUMNS)} FROM {self.s.sites_table}")
        rows = [r for r in rows if r.get("active") is not False]
        return sorted(rows, key=lambda r: (r.get("site_name") or r["site_id"]).lower())

    def get_site(self, site_id: str) -> dict | None:
        rows = self._query(f"SELECT {', '.join(SITE_COLUMNS)} FROM {self.s.sites_table} WHERE site_id = %s", (site_id,))
        return rows[0] if rows else None

    def list_points(self, site_id: str) -> list[dict]:
        rows = self._query(f"SELECT {', '.join(POINT_COLUMNS)} FROM {self.s.points_table} WHERE site_id = %s", (site_id,))
        rows = [r for r in rows if r.get("active") is not False]
        return sorted(rows, key=lambda r: ((r.get("equipment") or ""), (r.get("point_name") or r["point_id"])))

    def get_point(self, site_id: str, point_id: str) -> dict | None:
        rows = self._query(f"SELECT {', '.join(POINT_COLUMNS)} FROM {self.s.points_table} "
                           "WHERE site_id = %s AND point_id = %s", (site_id, point_id))
        return rows[0] if rows else None
