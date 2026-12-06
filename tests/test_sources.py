"""Live system data source: ScyllaDB metadata + InfluxDB readings.

The InfluxDB part runs the real influxdb-client against a local HTTP server
that answers like InfluxDB 2.x; the ScyllaDB part runs ScyllaMetadata against
a stand-in for the driver's Cluster/Session.
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import cassandra.cluster
import numpy as np
import openpyxl
import pandas as pd
import pytest

from app import create_app
from app.routes import source as source_routes
from app.services.data_loader import extract_series, read_table
from app.services.sources import build_export_frame, build_flux
from app.services.sources.influx_data import chunks
from upstream_fakes import FakeCluster, FakeInfluxServer
from tools import seed_upstream_from_file as seed

SITE = {"site_id": "la-z-boy-jensen-beach", "site_name": "La-Z-Boy Jensen Beach", "customer": "La-Z-Boy",
        "city": "Jensen Beach, FL", "timezone": "America/New_York", "active": True}
POINT = {"site_id": SITE["site_id"], "point_id": "la-z-boy-jensen-beach.ahu1.ch0", "equipment": "AHU 1", "channel": 0,
         "point_name": "AHU 1 (channel 0)", "quantity": "temperature", "units": "Fahrenheit",
         "influx_bucket": "building_data", "influx_measurement": "sensor_reading", "influx_field": "value",
         "interval_seconds": 900, "active": True}


def synthetic_export(path, n=3000):
    """An export like La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx, crossing the
    end of daylight saving (2 Nov 2025), with jittered ~15-min readings and a 2 h gap."""
    rng = np.random.default_rng(7)
    t0 = pd.Timestamp("2025-10-20 11:29:27", tz="America/New_York").tz_convert("UTC")
    steps = 900 + rng.integers(-20, 20, n)
    steps[1500] = 7200                                          # a 2-hour gap
    times = t0 + pd.to_timedelta(np.cumsum(steps), unit="s")
    local = times.tz_convert("America/New_York")
    vals = np.round(73 + 2 * np.sin(np.arange(n) / 40) + rng.normal(0, .2, n), 4)
    vals[900] = 90.0                                            # a spike
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)"])
    ws.append(["MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit"])
    for tl, tu, v in zip(local, times, vals):
        ws.append([dt.datetime(tl.year, tl.month, tl.day), dt.time(tl.hour, tl.minute, tl.second), "America/New_York",
                   int(tu.timestamp()), "Day" if 7 <= tl.hour < 19 else "Night", float(v)])
    wb.save(path)
    return path


@pytest.fixture(scope="module")
def export_file(tmp_path_factory):
    return synthetic_export(tmp_path_factory.mktemp("exp") / "Jensen_Beach_sample.xlsx")


@pytest.fixture(scope="module")
def readings(export_file):
    r, _, _, _ = seed.read_export(str(export_file))
    return r


@pytest.fixture
def live(monkeypatch, readings, tmp_path):
    """App wired to the fake InfluxDB server and fake ScyllaDB driver."""
    monkeypatch.setattr(cassandra.cluster, "Cluster", FakeCluster)
    FakeCluster.tables = {"sites": [SITE], "points": [POINT]}
    FakeCluster.fail = False
    with FakeInfluxServer({POINT["point_id"]: readings}) as influx:
        monkeypatch.setenv("APP_MODE", "local")
        monkeypatch.setenv("INFLUX_URL", influx.url)
        monkeypatch.setenv("INFLUX_TOKEN", "test-token")
        monkeypatch.setenv("INFLUX_ORG", "titanium")
        monkeypatch.setenv("SCYLLA_HOSTS", "10.0.0.21, 10.0.0.22")
        monkeypatch.setenv("SCYLLA_USERNAME", "analytics_ro")
        monkeypatch.setenv("SCYLLA_PASSWORD", "secret-pw")
        source_routes._stores.clear()
        app = create_app()
        app.config["TESTING"] = True
        yield app.test_client(), influx
        source_routes._stores.clear()


# ------------------------------------------------------------------ pieces
def test_flux_query_is_escaped_and_bounded():
    q = build_flux("building_data", "sensor_reading", "value", 'x"y\\z',
                   dt.datetime(2025, 8, 1, tzinfo=dt.timezone.utc), dt.datetime(2025, 9, 1, tzinfo=dt.timezone.utc))
    assert 'r.point_id == "x\\"y\\\\z"' in q
    assert "range(start: 2025-08-01T00:00:00Z, stop: 2025-09-01T00:00:00Z)" in q
    assert "aggregateWindow" not in q                         # raw readings, like the export


def test_chunks_cover_the_range_without_overlap():
    a, b = dt.datetime(2025, 1, 1), dt.datetime(2025, 4, 15)
    parts = list(chunks(a, b, 31))
    assert parts[0][0] == a and parts[-1][1] == b
    assert all(p[1] == q[0] for p, q in zip(parts, parts[1:]))


def test_builder_rebuilds_the_export_layout(readings):
    f = build_export_frame(SITE, POINT, readings)
    assert list(f.columns) == ["Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)"]
    assert list(f.iloc[0]) == ["MM/DD/YYYY", "hh:mm:ss", "", "seconds", "", "Fahrenheit"]
    assert f.iloc[1]["Timestamp (UTC)"] == int(readings["time"].iloc[0].timestamp())


def test_live_data_reads_exactly_like_the_file(export_file, readings, tmp_path):
    """Same timestamps and values as uploading the export file itself (incl. the DST change)."""
    p = tmp_path / "live.csv"
    build_export_frame(SITE, POINT, readings).to_csv(p, index=False)
    t1, v1 = extract_series(read_table(str(p)), "DateTime", "AHU 1 (channel 0) [Fahrenheit]")
    df_file = pd.read_excel(export_file)
    from app.services.data_loader import normalize_layout
    df_file = normalize_layout(df_file)
    t2, v2 = extract_series(df_file, "DateTime", "AHU 1 (channel 0) [Fahrenheit]")
    assert list(t1) == list(t2) and np.allclose(v1, v2)


def test_seed_tool_writes_cql_and_line_protocol(export_file, tmp_path):
    assert seed.main([str(export_file), "--out-dir", str(tmp_path)]) == 0
    cql = (tmp_path / "scylla_seed.cql").read_text()
    assert "INSERT INTO titanium_meta.sites" in cql and "'America/New_York'" in cql
    assert "'la-z-boy-jensen-beach.ahu1.ch0'" in cql and "'Fahrenheit'" in cql
    first = (tmp_path / "influx_seed.lp").read_text().splitlines()[0]
    assert first.startswith("sensor_reading,site_id=la-z-boy-jensen-beach,point_id=la-z-boy-jensen-beach.ahu1.ch0,day_night=")
    assert first.split(" ")[-1].isdigit() and int(first.split(" ")[-1]) > 1_700_000_000


# ------------------------------------------------------------------ endpoints
def test_status_and_dropdowns(live):
    c, _ = live
    st = c.get("/api/source/status").get_json()
    assert st["configured"] is True and "secret" not in str(st) and "10.0.0.21" not in str(st)
    sites = c.get("/api/source/sites").get_json()["sites"]
    assert sites == [{"site_id": SITE["site_id"], "site_name": "La-Z-Boy Jensen Beach",
                      "city": "Jensen Beach, FL", "timezone": "America/New_York"}]
    pts = c.get(f"/api/source/points?site_id={SITE['site_id']}").get_json()["points"]
    assert pts[0]["point_id"] == POINT["point_id"] and pts[0]["units"] == "Fahrenheit"
    assert FakeCluster.last_kwargs["contact_points"] == ["10.0.0.21", "10.0.0.22"]
    assert FakeCluster.last_kwargs["port"] == 9042


def test_load_then_analyze_matches_upload(live, export_file, readings):
    c, influx = live
    r = c.post("/api/source/load", json={"site_id": SITE["site_id"], "point_id": POINT["point_id"],
                                         "date_from": "2025-10-01", "date_to": "2025-12-31"})
    d = r.get_json()
    assert r.status_code == 200, d
    assert d["row_count"] == len(readings) and "AHU 1 (channel 0) [Fahrenheit]" in d["columns"]
    assert d["source"]["timezone"] == "America/New_York" and d["filename"].endswith("(live)")
    assert len(influx.queries) == 3                              # 92 days in 31-day chunks
    with open(export_file, "rb") as fh:
        up = c.post("/api/upload", data={"file": (fh, "Jensen_Beach_sample.xlsx")}).get_json()
    body = {"timestamp_column": "DateTime", "value_column": "AHU 1 (channel 0) [Fahrenheit]"}
    a_live = c.post("/api/analyze", json={**body, "token": d["token"]}).get_json()
    a_file = c.post("/api/analyze", json={**body, "token": up["token"]}).get_json()
    assert a_live["summary"] == a_file["summary"]
    assert a_live["summary"]["skipped_readings"] == 1           # Max time gap works on live data too
    assert [x["Value"] for x in a_live["rows"]] == [x["Value"] for x in a_file["rows"]]


def test_to_date_is_included_in_site_local_time(live):
    c, influx = live
    c.post("/api/source/load", json={"site_id": SITE["site_id"], "point_id": POINT["point_id"],
                                     "date_from": "2025-11-01", "date_to": "2025-11-01"})
    # 1 Nov 2025 00:00 EDT = 04:00 UTC ... 2 Nov 00:00 EDT = 04:00 UTC
    assert "range(start: 2025-11-01T04:00:00Z, stop: 2025-11-02T04:00:00Z)" in influx.queries[-1]


@pytest.mark.parametrize("body,code,text", [
    ({"site_id": "", "point_id": ""}, 400, "Choose a site"),
    ({"site_id": "la-z-boy-jensen-beach", "point_id": "nope", "date_from": "2025-10-01", "date_to": "2025-10-02"}, 404, "not in the metadata"),
    ({"site_id": "la-z-boy-jensen-beach", "point_id": "la-z-boy-jensen-beach.ahu1.ch0", "date_from": "2025-10-05", "date_to": "2025-10-01"}, 400, "on or after"),
    ({"site_id": "la-z-boy-jensen-beach", "point_id": "la-z-boy-jensen-beach.ahu1.ch0", "date_from": "2020-01-01", "date_to": "2025-10-01"}, 400, "at most"),
    ({"site_id": "la-z-boy-jensen-beach", "point_id": "la-z-boy-jensen-beach.ahu1.ch0", "date_from": "2024-01-01", "date_to": "2024-01-31"}, 404, "No readings"),
    ({"site_id": "la-z-boy-jensen-beach", "point_id": "la-z-boy-jensen-beach.ahu1.ch0", "date_from": "soon", "date_to": "later"}, 400, "Dates must"),
])
def test_load_errors_are_clear(live, body, code, text):
    c, _ = live
    r = c.post("/api/source/load", json=body)
    assert r.status_code == code and text in r.get_json()["error"]


def test_wrong_influx_token_gives_a_clear_error_without_secrets(live, monkeypatch):
    c, _ = live
    monkeypatch.setenv("INFLUX_TOKEN", "wrong-token")
    source_routes._stores.clear()
    r = c.post("/api/source/load", json={"site_id": SITE["site_id"], "point_id": POINT["point_id"],
                                         "date_from": "2025-10-01", "date_to": "2025-10-31"})
    msg = r.get_json()["error"]
    assert r.status_code == 502 and "InfluxDB query failed" in msg and "wrong-token" not in msg


def test_scylla_unreachable_gives_a_clear_error(live):
    c, _ = live
    FakeCluster.fail = True
    source_routes._stores.clear()
    r = c.get("/api/source/sites")
    assert r.status_code == 502 and "Could not connect to ScyllaDB" in r.get_json()["error"]
    assert "secret-pw" not in r.get_json()["error"]


def test_not_configured(monkeypatch):
    for k in ("INFLUX_URL", "INFLUX_TOKEN", "SCYLLA_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_MODE", "local")
    source_routes._stores.clear()
    c = create_app().test_client()
    st = c.get("/api/source/status").get_json()
    assert st["configured"] is False and "[scylla] hosts" in st["missing"]
    assert "not configured" in c.get("/api/source/sites").get_json()["error"]


def test_live_endpoints_need_login_in_server_mode(monkeypatch):
    monkeypatch.setenv("APP_MODE", "server")
    monkeypatch.setenv("APP_PASSWORD", "Test12345")
    monkeypatch.setenv("APP_SECRET_KEY", "x" * 64)
    c = create_app().test_client()
    assert c.get("/api/source/sites").status_code == 401
    assert c.post("/api/source/load", json={}).status_code == 401
