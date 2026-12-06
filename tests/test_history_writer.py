"""History database: every analysis (and its report) is saved - against a fake SQL Server."""
import io
import json

import numpy as np
import pandas as pd
import pytest

from app.services import history_writer as hw
from app.services.history_db import HistorySettings
from history_fakes import FakeDb

ENV = ["APP_MODE", "APP_PASSWORD", "APP_SECRET_KEY", "OPENAI_API_KEY", "APP_REFERENCE_DOCUMENT", "APP_REPORTS_FOLDER"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(tmp_path / "none.ini"))
    monkeypatch.setenv("APP_CONFIG", str(tmp_path / "none_shared.ini"))
    monkeypatch.setenv("APP_REPORTS_FOLDER", str(tmp_path / "reports_out"))


@pytest.fixture
def db(monkeypatch):
    fake = FakeDb()
    fake.add("ta.Site", SiteName="Jensen Beach", Timezone="America/New_York")
    fake.add("ta.Sensor", SiteId=1, EquipmentName="AHU 1", ChannelName="AHU 1 (channel 0)",
             Measurement="Temperature", UnitName="Fahrenheit", UnitSymbol="°F")
    settings = HistorySettings(enabled=True, server="localhost", background=False, auto_save=True)
    monkeypatch.setattr(hw, "_settings", lambda: settings)
    monkeypatch.setattr(hw, "_connect", fake.connect)
    return fake


def export_csv(n=300, gap_after=150, gap_minutes=120) -> bytes:
    """The upstream export layout: units row, Date/Time/Timezone/epoch/Day-Night/value; one long gap."""
    t0 = pd.Timestamp("2026-01-05 00:00", tz="America/New_York")
    times = [t0 + pd.Timedelta(minutes=15 * i) for i in range(n)]
    times = times[:gap_after] + [t + pd.Timedelta(minutes=gap_minutes) for t in times[gap_after:]]
    rng = np.random.default_rng(3)
    vals = 70 + 3 * np.sin(np.arange(n) / 12) + rng.normal(0, 0.2, n)
    lines = ["Date,Time,Timezone,Timestamp (UTC),Day/Night,AHU 1 (channel 0)",
             "MM/DD/YYYY,hh:mm:ss,,seconds,,Fahrenheit"]
    for t, v in zip(times, vals):
        dn = "Day" if 7 <= t.hour < 19 else "Night"
        lines.append(f"{t:%m/%d/%Y},{t:%H:%M:%S},America/New_York,{int(t.timestamp())},{dn},{v:.4f}")
    return ("\n".join(lines) + "\n").encode()


def _client():
    from app import create_app
    return create_app().test_client()


def _upload(c, name="Jensen_Beach_AHU1_test.csv", data=None):
    r = c.post("/api/upload", data={"file": (io.BytesIO(data or export_csv()), name)},
               content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _analyze(c, token, **extra):
    body = {"token": token, "value_column": "AHU 1 (channel 0) [Fahrenheit]", "max_gap_minutes": 30}
    body.update(extra)
    r = c.post("/api/analyze", json=body)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_analysis_is_saved_with_file_readings_results_and_gaps(db):
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    assert d["history"] == {"run_id": 1, "status": "saved"}
    # known sensor reused (no new site / sensor)
    assert len(db.rows("ta.Site")) == 1 and len(db.rows("ta.Sensor")) == 1
    sf = db.rows("ta.SourceFile")[0]
    assert sf["FileName"] == "Jensen_Beach_AHU1_test.csv" and sf["SourceType"] == "Upload" and sf["SensorId"] == 1
    assert sf["FileContent"] == export_csv() and len(sf["FileSha256"]) == 32 and sf["LoadStatus"] == "Loaded"
    # raw readings: the whole file (also the reading removed by the gap), file lines from 3 (header + units)
    raw = db.rows("ta.RawReading")
    assert len(raw) == 300 and raw[0]["SourceRowNumber"] == 3
    assert raw[0]["TimezoneText"] == "America/New_York" and raw[0]["DayNightText"] in ("Day", "Night")
    assert raw[0]["DateText"] == "2026-01-05 00:00:00" and raw[0]["EpochText"].isdigit()
    # run: parameters and Max time gap
    run = db.rows("ta.AnalysisRun")[0]
    assert run["MaxGapMinutes"] == 30 and run["SkippedReadings"] == 1 and run["ReadingsInFile"] == 300
    assert run["ValueColumn"] == "AHU 1 (channel 0) [Fahrenheit]" and run["Status"] == "ResultsLoaded"
    assert json.loads(run["ParametersJson"])["max_gap_minutes"] == 30 and "token" not in run["ParametersJson"]
    assert "RunBy" not in run and json.loads(run["SummaryJson"])["skipped_readings"] == 1
    # results: kept readings only, with TimeGap_min and Day/Night
    res = db.rows("ta.AnalysisResult")
    assert len(res) == 299 == run["ResultRowCount"] == len(d["rows"])
    assert res[0]["TimeGap_min"] is None and res[1]["TimeGap_min"] == "15.0"
    assert {r["Day/Night"] for r in res} == {"Day", "Night"} and res[0]["ExtremeFlag"] in ("True", "False")
    rf = db.rows("ta.ResultFile")[0]
    head = rf["FileContent"].decode("utf-8-sig").splitlines()[0]
    assert head.startswith("Timestamp,Value,") and head.endswith("TimeGap_min,Day/Night")
    # time gap: the removed reading and the one before it
    gap = db.rows("ta.TimeGap")
    assert len(gap) == 1 and gap[0]["GapMinutes"] == 135 and gap[0]["AfterSourceRow"] == 153
    assert gap[0]["MeasuredOn"] == "UTC" and "Before: Timezone" in json.loads(gap[0]["ContextJson"])


def test_same_file_is_stored_once(db):
    c = _client()
    up = _upload(c)
    _analyze(c, up["token"])
    d = _analyze(c, up["token"], k_e=3, date_from="2026-01-05T06:00", date_to="2026-01-07T00:00")
    assert d["history"]["run_id"] == 2
    assert len(db.rows("ta.SourceFile")) == 1 and len(db.rows("ta.RawReading")) == 300
    run2 = db.rows("ta.AnalysisRun")[1]
    assert run2["K_E"] == 3 and str(run2["DateFrom"]) == "2026-01-05 06:00:00" and run2["SourceFileId"] == 1


def test_unknown_sensor_gets_a_site_and_sensor(db):
    c = _client()
    data = export_csv().replace(b"AHU 1 (channel 0)", b"AHU 7 (channel 2)")
    up = _upload(c, "other.csv", data)
    d = _analyze(c, up["token"], value_column="AHU 7 (channel 2) [Fahrenheit]")
    assert d["history"]["status"] == "saved"
    site = db.rows("ta.Site")[1]
    sensor = db.rows("ta.Sensor")[1]
    assert site["SiteName"] == "Uploaded files" and site["Timezone"] == "America/New_York"
    assert sensor["ChannelName"] == "AHU 7 (channel 2)" and sensor["EquipmentName"] == "AHU 7"
    assert sensor["UnitName"] == "Fahrenheit" and sensor["UnitSymbol"] == "°F" and sensor["Measurement"] == "Temperature"


def test_live_load_is_recorded_as_live(db, tmp_path):
    from app.config import Config
    c = _client()
    up = _upload(c)
    path = Config.UPLOAD_DIR / up["token"]
    hw.remember(path, type="Live", filename="Jensen - AHU 1 2026-01-05 to 2026-01-08 (live).csv",
                site_id="la-z-boy-jensen-beach", site_name="La-Z-Boy Jensen Beach", timezone="America/New_York",
                point_id="AHU1-T", point_name="AHU 1 (channel 0)", units="Fahrenheit", equipment="AHU 1")
    _analyze(c, up["token"])
    sf = db.rows("ta.SourceFile")[0]
    assert sf["SourceType"] == "Live" and json.loads(sf["SourceRef"])["point_id"] == "AHU1-T"
    assert db.rows("ta.Site")[1]["SiteName"] == "La-Z-Boy Jensen Beach"


def test_report_is_saved_with_its_run(db):
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    cols = list(d["rows"][0].keys())
    csv = pd.DataFrame(d["rows"], columns=cols).to_csv(index=False)
    r = c.post("/api/ai-report", data={"file": (io.BytesIO(csv.encode()), "res.csv"), "location": "Jensen Beach, AHU 1",
                                       "units": "°F", "format": "both", "run_id": str(d["history"]["run_id"]),
                                       "scope": "page"}, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    out = r.get_json()
    assert out["history"]["report_ids"] == [1, 2]
    rep = db.rows("ta.Report")
    assert [x["FileName"][-5:] for x in rep] == [".docx", ".xlsx"]
    assert rep[0]["AnalysisRunId"] == 1 and rep[0]["ResultFileId"] == 1 and rep[0]["Scope"] == "page"
    assert rep[0]["AISource"] == "built-in" and rep[0]["ReportContent"][:2] == b"PK"
    assert json.loads(rep[0]["FactsJson"])["period_start"].startswith("2026-01-05")


def test_report_without_run_is_not_saved(db):
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    csv = pd.DataFrame(d["rows"]).to_csv(index=False)
    r = c.post("/api/ai-report", data={"file": (io.BytesIO(csv.encode()), "res.csv"), "location": "X"},
               content_type="multipart/form-data")
    assert r.status_code == 200 and "history" not in r.get_json() and not db.rows("ta.Report")


def test_switched_off_does_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(hw, "_connect", lambda s: called.append(1))
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    assert "history" not in d and not called


def test_database_down_does_not_break_the_analysis(db, monkeypatch):
    def down(settings):
        raise RuntimeError("Could not connect to SQL Server: login timeout")
    monkeypatch.setattr(hw, "_connect", down)
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    assert len(d["rows"]) == 299 and "login timeout" in d["history"]["error"]


def test_failed_results_load_marks_the_run_failed(db):
    db.fail_on = "usp_LoadAnalysisResults"
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    assert d["history"] == {"run_id": 1, "status": "failed"}
    assert db.rows("ta.AnalysisRun")[0]["Status"] == "Failed"
    assert db.rows("ta.SourceFile")[0]["LoadStatus"] == "Loaded"     # the file itself was saved


def test_background_save(db, monkeypatch):
    settings = HistorySettings(enabled=True, server="localhost", background=True, auto_save=True)
    monkeypatch.setattr(hw, "_settings", lambda: settings)
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    assert d["history"] == {"run_id": 1, "status": "saving"}
    hw.wait()
    assert len(db.rows("ta.AnalysisResult")) == 299 and len(db.rows("ta.RawReading")) == 300
    assert len(d["rows"]) == 299 and "Day/Night" in d["rows"][0]     # the listing extras were not disturbed


def test_reset_removes_the_side_car(db):
    from app.config import Config
    c = _client()
    up = _upload(c)
    side = Config.UPLOAD_DIR / (up["token"] + ".meta.json")
    assert side.exists()
    c.post("/api/reset", json={"token": up["token"]})
    assert not side.exists()


def test_helpers():
    assert hw.split_channel("AHU 1 (channel 0) [Fahrenheit]") == ("AHU 1 (channel 0)", "Fahrenheit")
    assert hw.split_channel("Value") == ("Value", "")
    assert hw._value_text(1e-05) == "0.000010" and hw._value_text(float("nan")) is None
    assert hw._text(True) == "True" and hw._text(np.float64(2.5)) == "2.5" and hw._text(None) is None
    assert hw._day_night("night") == "Night" and hw._day_night("dusk") is None
    assert hw._json({"a": float("nan"), "b": [np.inf], "c": np.int64(2)}) == '{"a": null, "b": [null], "c": 2}'


# ------------------------------------------------------------------ on demand (default: auto_save = false)
@pytest.fixture
def on_demand(db, monkeypatch):
    settings = HistorySettings(enabled=True, server="localhost", background=False, auto_save=False)
    monkeypatch.setattr(hw, "_settings", lambda: settings)
    return db


def _report(c, rows, **extra):
    csv = pd.DataFrame(rows).to_csv(index=False)
    data = {"file": (io.BytesIO(csv.encode()), "res.csv"), "location": "Jensen Beach, AHU 1", "units": "°F",
            "format": "both", "scope": "all"}
    data.update(extra)
    r = c.post("/api/ai-report", data=data, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_on_demand_nothing_saved_until_clicked(on_demand):
    db = on_demand
    c = _client()
    assert c.get("/api/history/status").get_json() == {"enabled": True, "auto_save": False}
    up = _upload(c)
    d = _analyze(c, up["token"])
    assert "history" not in d and not db.rows("ta.AnalysisRun") and db.connects == 0
    rep = _report(c, d["rows"])
    assert "history" not in rep and not db.rows("ta.Report")
    # Save to history (analysis): same payload as Analyze
    body = {"token": up["token"], "value_column": "AHU 1 (channel 0) [Fahrenheit]", "max_gap_minutes": 30}
    r = c.post("/api/history/save-analysis", json=body)
    assert r.status_code == 200 and r.get_json()["history"] == {"run_id": 1, "status": "saved"}
    assert len(db.rows("ta.AnalysisResult")) == 299 and len(db.rows("ta.TimeGap")) == 1
    # Save to history (each report)
    for i, rr in enumerate(rep["reports"], start=1):
        r = c.post("/api/history/save-report", json={"token": rr["token"], "run_id": 1})
        assert r.status_code == 200 and r.get_json()["history"]["report_ids"] == [i]
    saved = db.rows("ta.Report")
    assert [x["FileName"][-5:] for x in saved] == [".docx", ".xlsx"] and saved[0]["AnalysisRunId"] == 1
    assert saved[0]["Scope"] == "all" and json.loads(saved[0]["FactsJson"])["period_start"].startswith("2026-01-05")
    assert json.loads(saved[0]["ReportTextJson"])["source"] == "built-in"
    # clicking again does not store the report twice
    r = c.post("/api/history/save-report", json={"token": rep["reports"][0]["token"], "run_id": 1})
    assert r.get_json()["history"]["report_ids"] == [1] and len(db.rows("ta.Report")) == 2


def test_on_demand_errors(on_demand):
    c = _client()
    up = _upload(c)
    d = _analyze(c, up["token"])
    rep = _report(c, d["rows"], scope="file")
    r = c.post("/api/history/save-report", json={"token": rep["reports"][0]["token"], "run_id": 1})
    assert r.status_code == 400 and "saved results file" in r.get_json()["error"]
    r = c.post("/api/history/save-report", json={"token": "0" * 16, "run_id": 1})
    assert r.status_code == 404
    rep = _report(c, d["rows"])
    r = c.post("/api/history/save-report", json={"token": rep["reports"][0]["token"], "run_id": 99})
    assert r.status_code == 502 and "not in the history database" in r.get_json()["error"]
    r = c.post("/api/history/save-analysis", json={"token": "nope.csv", "value_column": "x"})
    assert r.status_code == 400


def test_switched_off_status_and_button_refused(monkeypatch):
    c = _client()
    assert c.get("/api/history/status").get_json()["enabled"] is False
    r = c.post("/api/history/save-analysis", json={"token": "x.csv", "value_column": "v"})
    assert r.status_code == 400 and "switched off" in r.get_json()["error"]
