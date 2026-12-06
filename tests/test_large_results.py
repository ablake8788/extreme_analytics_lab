"""Large "All sensors" results: /api/analyze sends the counts of every sensor plus the
readings of one sensor, and /api/analyze/view sends another sensor's readings.
Also the fast sheet list (workbook.xml) and the vectorised series labels."""
import io
from datetime import datetime, timedelta

import openpyxl
import pytest

from app import create_app
from app.config import Config
from app.services import data_loader as dl
from app.services import result_cache

VALUE = "AHU 1 (channel 0)"
SENSORS = ["AAAA0001-0000-0000-0000-000000000001", "BBBB0002-0000-0000-0000-000000000002",
           "CCCC0003-0000-0000-0000-000000000003"]
N = 120                                     # readings per sensor


def _workbook() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Readings"
    ws.append(["Site", "SensorCategory", "SensorID", "Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", VALUE])
    ws.append([None, None, None, "MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit"])
    for s, sid in enumerate(SENSORS):
        t = datetime(2026, 6, 1, 0, 0) + timedelta(minutes=2 * s)
        for i in range(N):
            tt = t + timedelta(minutes=15 * i)
            v = 70 + s + (i % 7) * 0.3 + (8 if i == 60 + s else 0)          # one spike per sensor
            ws.append(["Site A", "AHU1 temperature", sid, datetime(tt.year, tt.month, tt.day), tt.time(),
                       "America/New_York", int((tt + timedelta(hours=4)).timestamp()),
                       "Day" if 7 <= tt.hour < 19 else "Night", v])
    ws2 = wb.create_sheet("Notes")
    ws2.append(["just notes"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(Config, "LARGE_RESULT_ROWS", 100)          # 3 x 120 rows counts as large here
    result_cache.clear()
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def _upload(client):
    r = client.post("/api/upload", data={"file": (io.BytesIO(_workbook()), "three.xlsx")},
                    content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert d["sheets"] == ["Readings", "Notes"]                        # read from workbook.xml
    value = next(c for c in d["columns"] if c.startswith(VALUE))
    return {"token": d["token"], "sheet": "Readings", "timestamp_column": "", "value_column": value,
            "filters": {"Site": "Site A", "SensorCategory": "AHU1 temperature", "SensorID": dl.ALL}}


def test_large_result_sends_one_sensor_and_every_sensors_counts(client):
    payload = _upload(client)
    d = client.post("/api/analyze", json=payload).get_json()
    big = d["large"]
    assert big["count"] == 3 and len(big["sensors"]) == 3
    assert big["total_rows"] == big["overall"]["row_count"] == sum(x["row_count"] for x in big["sensors"])
    assert "groups" not in big["overall"]
    first = big["sensors"][0]
    assert len(d["rows"]) == first["row_count"] == d["summary"]["row_count"]
    assert {r["SensorID"] for r in d["rows"]} == {first["sensor_id"]}
    assert d["summary"]["series"][0]["sensor_id"] == first["sensor_id"]
    assert d["listing_columns"] == ["Site", "SensorCategory", "SensorID", "Day/Night"]
    assert d["category_columns"] == ["Day/Night"]
    assert d["summary"]["extreme_periods"] == first["extreme_periods"]


def test_view_sends_another_sensor(client):
    payload = _upload(client)
    big = client.post("/api/analyze", json=payload).get_json()["large"]
    v = client.post("/api/analyze/view", json={**payload, "result_id": big["result_id"], "series": 2}).get_json()
    want = big["sensors"][2]
    assert v["large"]["index"] == 2
    assert len(v["rows"]) == want["row_count"]
    assert {r["SensorID"] for r in v["rows"]} == {want["sensor_id"]}
    assert all(r["SensorID"] == want["sensor_id"] for r in v["removed_rows"])


def test_view_errors(client):
    payload = _upload(client)
    big = client.post("/api/analyze", json=payload).get_json()["large"]
    r = client.post("/api/analyze/view", json={"result_id": big["result_id"], "series": 9})
    assert r.status_code == 400 and "no sensor number 10" in r.get_json()["error"]
    r = client.post("/api/analyze/view", json={"result_id": "gone", "series": 0})
    assert r.status_code == 400 and "run the analysis again" in r.get_json()["error"]


def test_small_or_single_sensor_results_are_sent_whole(client, monkeypatch):
    payload = _upload(client)
    one = dict(payload, filters={"Site": "Site A", "SensorCategory": "AHU1 temperature", "SensorID": SENSORS[1]})
    d = client.post("/api/analyze", json=one).get_json()
    assert "large" not in d and {r["SensorID"] for r in d["rows"]} == {SENSORS[1]}
    monkeypatch.setattr(Config, "LARGE_RESULT_ROWS", 0)               # 0 = always everything
    d = client.post("/api/analyze", json=payload).get_json()
    assert "large" not in d and {r["SensorID"] for r in d["rows"]} == set(SENSORS)


def test_series_labels_follow_site_and_sensor(tmp_path):
    p = tmp_path / "f.xlsx"
    p.write_bytes(_workbook())
    df = dl.read_table(str(p))
    value = next(c for c in df.columns if c.startswith(VALUE))
    dl.extract_series(df, None, value, filters={"Site": "Site A", "SensorID": dl.ALL})
    groups = dl.last_series_groups()
    assert len(groups) == 3 * N
    assert list(dict.fromkeys(groups)) == [f"Site A - {s}" for s in SENSORS]
