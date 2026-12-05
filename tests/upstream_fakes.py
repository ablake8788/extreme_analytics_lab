"""Stand-ins for the upstream systems, used by the tests.

FakeInfluxServer - a real HTTP server that answers InfluxDB 2.x /api/v2/query
                   with annotated CSV, so the real influxdb-client is exercised.
FakeCluster      - replaces cassandra.cluster.Cluster; answers the SELECTs
                   that ScyllaMetadata runs against in-memory rows.
"""
from __future__ import annotations

import json
import re
import threading

import pandas as pd
from werkzeug.serving import make_server
from werkzeug.wrappers import Request, Response


class FakeInfluxServer:
    def __init__(self, readings: dict, token: str = "test-token"):
        """readings: {point_id: DataFrame[time (UTC), value, day_night]}"""
        self.readings = readings
        self.token = token
        self.queries: list[str] = []
        self._srv = make_server("127.0.0.1", 0, self._app, threaded=True)
        self.url = f"http://127.0.0.1:{self._srv.server_port}"
        self._t = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()

    @Request.application
    def _app(self, req: Request):
        if req.path == "/ping":
            return Response(status=204, headers={"X-Influxdb-Version": "v2.7.10", "X-Influxdb-Build": "OSS"})
        if req.path != "/api/v2/query":
            return Response("not found", status=404)
        if req.headers.get("Authorization") != f"Token {self.token}":
            return Response(json.dumps({"code": "unauthorized", "message": "unauthorized access"}),
                            status=401, content_type="application/json")
        q = json.loads(req.get_data(as_text=True))["query"]
        self.queries.append(q)
        start = pd.Timestamp(re.search(r"range\(start: (\S+), stop: (\S+)\)", q).group(1))
        stop = pd.Timestamp(re.search(r"range\(start: (\S+), stop: (\S+)\)", q).group(2))
        pid = re.search(r'r\.point_id == "([^"]*)"', q).group(1)
        df = self.readings.get(pid)
        lines = ["#datatype,string,long,dateTime:RFC3339,double,string",
                 "#group,false,false,false,false,true",
                 "#default,_result,,,,",
                 ",result,table,_time,_value,day_night"]
        if df is not None:
            sel = df[(df["time"] >= start) & (df["time"] < stop)]
            for table, (dn, g) in enumerate(sel.groupby("day_night", sort=True)):   # one table per tag value
                for t, v in zip(g["time"], g["value"]):
                    lines.append(f",,{table},{t.strftime('%Y-%m-%dT%H:%M:%SZ')},{v!r},{dn}")
        body = "\r\n".join(lines) + "\r\n\r\n"
        return Response(body, content_type="text/csv; charset=utf-8")


class FakeSession:
    def __init__(self, tables: dict):
        self.tables = tables
        self.row_factory = None
        self.default_timeout = None
        self.executed: list = []

    def execute(self, cql: str, params=()):
        self.executed.append((cql, tuple(params)))
        if "system.local" in cql:
            return [{"release_version": "2025.1.0"}]
        m = re.match(r"SELECT (.+?) FROM (\w+)(?: WHERE (.+))?$", cql.strip())
        cols = [c.strip() for c in m.group(1).split(",")]
        rows = self.tables[m.group(2)]
        if m.group(3):
            keys = re.findall(r"(\w+) = %s", m.group(3))
            rows = [r for r in rows if all(r.get(k) == v for k, v in zip(keys, params))]
        return [{c: r.get(c) for c in cols} for r in rows]


class FakeCluster:
    tables: dict = {}
    last_kwargs: dict = {}
    fail = False

    def __init__(self, **kwargs):
        FakeCluster.last_kwargs = kwargs

    def connect(self, keyspace):
        if FakeCluster.fail:
            raise ConnectionError("no route to host")
        assert keyspace
        return FakeSession(FakeCluster.tables)

    def shutdown(self):
        pass
