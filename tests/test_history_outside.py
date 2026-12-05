"""History 1.2: a file with several sensors at one site and an outside temperature is saved with the
sensor's details and the outside temperature, and the report rebuilt from history is the same as the
live "Generate report & chart" (chart with the red line, section 2b, summary)."""
import base64
import io
import json
import math

import numpy as np
import pandas as pd
import pytest

from app.services import history_reader as hr
from app.services import history_writer as hw
from app.services.history_db import HistorySettings
from app.services.history_writer import OUTSIDE_COLUMN, RESULT_COLUMNS
from history_fakes import FakeDb

ENV = ["APP_MODE", "APP_PASSWORD", "APP_SECRET_KEY", "OPENAI_API_KEY", "APP_REFERENCE_DOCUMENT", "APP_REPORTS_FOLDER"]
IDS = ["0D67DB89-EC85-4B9B-86D5-25CD90B05CB3", "FFEF4075-E09F-48A4-B901-7A6A73CCA62B"]
VALUE = "AHU 1 (channel 0) [Fahrenheit]"
OUTSIDE = "Outside Temperature [Fahrenheit]"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(tmp_path / "none.ini"))
    monkeypatch.setenv("APP_CONFIG", str(tmp_path / "none_shared.ini"))
    monkeypatch.setenv("APP_REPORTS_FOLDER", str(tmp_path / "reports_out"))


def populated_xlsx(n=700) -> bytes:
    """Like La-Z-Boy_Jensen_Beach_Populated_Outside_Temperature.xlsx: two sensors at one site, same channel."""
    rng = np.random.default_rng(5)
    parts = []
    for k, sid in enumerate(IDS):
        ts = pd.date_range("2025-08-01", periods=n, freq="15min")
        hour = np.asarray(ts.hour + ts.minute / 60, dtype=float)
        outside = 80 + 8 * np.sin((hour - 9) / 24 * 2 * np.pi) + rng.normal(0, .5, n)
        outside[100:130] = np.nan                       # outside temperature not measured for a while
        vals = 70 + 0.15 * (np.nan_to_num(outside, nan=80) - 80) + rng.normal(0, .3, n) + k
        vals[400:410] += 8                              # an excursion
        parts.append(pd.DataFrame({
            "DateTime": ts, VALUE: vals.round(4), OUTSIDE: np.round(outside, 1), "Customer": "La-Z-Boy",
            "Site": "La-Z-Boy Jensen Beach", "Address": f"Room {k + 1}", "Network Id": sid,
            "SensorCategory": "AHU1 temperature", "Sensor location": f"Floor {k + 1} meeting room (channel 0)",
            "SensorID": sid, "Timezone": "America/New_York",
            "Day/Night": np.where((ts.hour >= 7) & (ts.hour < 19), "Day", "Night")}))
    buf = io.BytesIO()
    pd.concat(parts, ignore_index=True).to_excel(buf, index=False)
    return buf.getvalue()


@pytest.fixture
def db(monkeypatch):
    fake = FakeDb()
    settings = HistorySettings(enabled=True, server="localhost", background=False, auto_save=True)
    monkeypatch.setattr(hw, "_settings", lambda: settings)
    monkeypatch.setattr(hw, "_connect", fake.connect)
    monkeypatch.setattr(hr, "_settings", lambda: settings)
    monkeypatch.setattr(hr, "_query", ReaderOverFake(fake).query)
    return fake


class ReaderOverFake:
    """Answers history_reader's SELECTs from what history_writer put in the fake database
    (typed like ta.usp_LoadAnalysisResults does)."""
    def __init__(self, db):
        self.db = db

    def query(self, sql, *p):
        if "COL_LENGTH" in sql:
            return [{"N": 8 if self.db.v12 else None}]
        if "WHERE ar.AnalysisRunId = ?" in sql:
            run = next((r for r in self.db.rows("ta.AnalysisRun") if r["AnalysisRunId"] == p[0]), None)
            if run is None:
                return []
            se = next(r for r in self.db.rows("ta.Sensor") if r["SensorId"] == run["SensorId"])
            si = next(r for r in self.db.rows("ta.Site") if r["SiteId"] == se["SiteId"])
            sf = next(r for r in self.db.rows("ta.SourceFile") if r["SourceFileId"] == run["SourceFileId"])
            out = {**run, "RunAtUtc": pd.Timestamp("2026-12-05 10:00").to_pydatetime(), "RunBy": None,
                   "SiteName": si["SiteName"], "ChannelName": se["ChannelName"], "UnitSymbol": se.get("UnitSymbol"),
                   "FileName": sf["FileName"]}
            if "SensorExternalId" in sql:
                out.update({k: se.get(k) for k in ("SensorExternalId", "SensorCategory", "SensorLocation",
                                                   "NetworkId", "Customer", "Address")})
            else:
                out.pop("OutsideColumn", None)
            return [out]
        if "FROM ta.AnalysisResult AS a WHERE" in sql:
            rows = [r for r in self.db.rows("ta.AnalysisResult") if r["AnalysisRunId"] == p[0]]
            names = list(RESULT_COLUMNS) + ([OUTSIDE_COLUMN] if OUTSIDE_COLUMN in sql else [])
            out = []
            for r in sorted(rows, key=lambda r: r["SourceRowNumber"]):
                d = {}
                for c in names:
                    v = r.get(c)
                    if c in hr.FLAG_COLUMNS:
                        v = v == "True"
                    elif c not in ("Timestamp", "EventStartTime", "EventEndTime", "State", "ExtremeDirection", "Day/Night"):
                        v = float(v) if v not in (None, "") else None
                    d[c] = v
                out.append(d)
            return out
        if "FROM ta.TimeGap" in sql:
            return [{"N": len([g for g in self.db.rows("ta.TimeGap") if g["AnalysisRunId"] == p[0]])}]
        raise AssertionError("unexpected query: " + sql[:80])


def _client():
    from app import create_app
    return create_app().test_client()


def _live_and_saved(db, sensor=0, **extra):
    c = _client()
    r = c.post("/api/upload", data={"file": (io.BytesIO(populated_xlsx()), "La-Z-Boy_Jensen_Beach_Populated.xlsx")},
               content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    body = {"token": r.get_json()["token"], "value_column": VALUE, "timestamp_column": "DateTime",
            "filters": {"SensorID": IDS[sensor]}, "max_gap_minutes": 0, **extra}
    a = c.post("/api/analyze", json=body).get_json()
    assert a["history"]["status"] == "saved", a.get("history")
    rep = c.post("/api/report", json=body).get_json()
    return a, rep, a["history"]["run_id"], c, body


def test_sensor_details_and_outside_temperature_are_saved(db):
    a, _, run_id, *_ = _live_and_saved(db, sensor=1)
    se = db.rows("ta.Sensor")[0]
    assert se["SensorExternalId"] == IDS[1] and se["NetworkId"] == IDS[1] and se["Customer"] == "La-Z-Boy"
    assert se["SensorCategory"] == "AHU1 temperature" and se["SensorLocation"].startswith("Floor 2")
    assert se["Address"] == "Room 2"
    assert db.rows("ta.Site")[0]["SiteName"] == "La-Z-Boy Jensen Beach"
    run = db.rows("ta.AnalysisRun")[0]
    assert run["OutsideColumn"] == OUTSIDE and json.loads(run["FiltersJson"]) == {"SensorID": IDS[1]}
    res = db.rows("ta.AnalysisResult")
    assert len(res) == len(a["rows"]) and sum(r[OUTSIDE_COLUMN] is not None for r in res) == len(res) - 30
    raw = db.rows("ta.RawReading")
    assert len(raw) == 700 and raw[0]["OutsideTempText"] is not None and raw[100]["OutsideTempText"] is None
    head = db.rows("ta.ResultFile")[0]["FileContent"].decode("utf-8-sig").splitlines()[0]
    assert head.endswith("Day/Night," + OUTSIDE)


def test_two_sensors_same_channel_one_site_are_two_sensors(db):
    c = _client()
    r = c.post("/api/upload", data={"file": (io.BytesIO(populated_xlsx()), "f.xlsx")}, content_type="multipart/form-data")
    tok = r.get_json()["token"]
    for sid in IDS + IDS[:1]:
        d = c.post("/api/analyze", json={"token": tok, "value_column": VALUE, "filters": {"SensorID": sid}}).get_json()
        assert d["history"]["status"] == "saved"
    assert [s["SensorExternalId"] for s in db.rows("ta.Sensor")] == IDS          # the 3rd run reuses sensor 1
    assert [r["SensorId"] for r in db.rows("ta.AnalysisRun")] == [1, 2, 1]


def _png_pixels(b):
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(b)).convert("RGB"), dtype=np.int16)


def test_history_report_is_the_same_as_the_live_report(db):
    a, live, run_id, *_ = _live_and_saved(db, max_gap_minutes=30)
    rep = hr.build_report(run_id)
    assert rep["run"]["reference_column"] == OUTSIDE and rep["run"]["sensor_id"] == IDS[0]
    assert rep["table"].attrs["reference"]["label"] == OUTSIDE
    # the Markdown: identical apart from the "Rebuilt from history run" line
    md = "\n".join(l for l in rep["markdown"].splitlines() if not l.startswith("*Rebuilt from history run"))
    assert "## 2b. Outside temperature" in live["markdown"]
    assert md.replace("\n\n\n", "\n\n") == live["markdown"].replace("\n\n\n", "\n\n")
    # the chart: the same picture (red line, gap shading and note included)
    lp, hp = _png_pixels(base64.b64decode(live["chart_png_base64"])), _png_pixels(rep["chart_png"])
    assert lp.shape == hp.shape and np.abs(lp - hp).max() <= 2
    red = (hp[..., 0] > 230) & (hp[..., 1] < 60) & (hp[..., 2] < 60)
    assert red.sum() > 200                                 # the bright red outside temperature line


def test_history_route_rows_carry_the_outside_column(db):
    _, _, run_id, c, _ = _live_and_saved(db)
    d = c.post(f"/api/history/runs/{run_id}/report", json={"include_rows": True}).get_json()
    assert d["run"]["reference_column"] == OUTSIDE, d.get("error")
    assert OUTSIDE in d["rows"][0] and "## 2b. Outside temperature" in d["markdown"]


def test_old_database_still_saves_and_rebuilds(db):
    db.v12 = False
    _, live, run_id, *_ = _live_and_saved(db)
    assert "OutsideColumn" not in db.rows("ta.AnalysisRun")[0] and "SensorExternalId" not in db.rows("ta.Sensor")[0]
    assert OUTSIDE_COLUMN not in db.rows("ta.AnalysisResult")[0]
    head = db.rows("ta.ResultFile")[0]["FileContent"].decode("utf-8-sig").splitlines()[0]
    assert head.endswith(OUTSIDE)                          # the results CSV still has it
    rep = hr.build_report(run_id)
    assert "reference" not in rep["table"].attrs and rep["chart_png"][:4] == b"\x89PNG"


def test_upgrade_scripts_cover_every_new_column():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "database" / "tables"
    up = (root / "03_upgrade_history_v1_2.sql").read_text(encoding="utf-8-sig")
    base = (root / "titanium_analytics_history.sql").read_text(encoding="utf-8-sig")
    for col in ("SensorExternalId", "SensorCategory", "SensorLocation", "NetworkId", "Customer", "Address",
                "FiltersJson", "OutsideColumn", "OutsideTempText", "OutsideTemperature", "UX_Sensor_Channel_External"):
        assert col in up and col in base, col
    assert up.count("\nGO") >= 15 and "IF COL_LENGTH" in up
