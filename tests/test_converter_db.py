"""File converter + history database (services/converter_db.py)."""
from datetime import date, datetime, time

import pytest

from app.services import converter_db as cdb
from app.services import file_converter as fc
from app.services import history_writer as hw
from app.services.history_db import HistorySettings
from history_fakes import FakeDb
from test_converter import IDS, source_xlsx, template_xlsx, clean_env  # noqa: F401  (fixture)


def fake_query(sql, *p):
    if "COL_LENGTH" in sql:
        return [{"N": 128}]
    if "FROM ta.Sensor AS se JOIN ta.Site" in sql:
        return [{"SensorExternalId": IDS[0], "SensorCategory": "AHU1 temperature", "SensorLocation": "DB lobby",
                 "NetworkId": "NET-1", "Customer": "La-Z-Boy", "Address": "4360 NW Federal Highway",
                 "SiteName": "La-Z-Boy Jensen Beach", "Timezone": "America/New_York", "ChannelName": "AHU 1 (channel 0)"},
                {"SensorExternalId": None, "SensorCategory": None, "SensorLocation": None, "NetworkId": None,
                 "Customer": None, "Address": None, "SiteName": "Jensen Beach", "Timezone": "America/New_York",
                 "ChannelName": "AHU 1 (channel 0)"}]
    if "MIN(rr.LocalDate)" in sql:
        return [{"SiteName": "La-Z-Boy Jensen Beach", "FirstDay": date(2026, 5, 25), "LastDay": date(2026, 5, 27), "Days": 3}]
    if "DATEPART(HOUR" in sql:
        assert p == ("La-Z-Boy Jensen Beach",)
        return [{"SiteName": "La-Z-Boy Jensen Beach", "LocalDate": date(2026, 5, 25), "H": 9, "T": 80.0, "N": 4},
                {"SiteName": "La-Z-Boy Jensen Beach", "LocalDate": date(2026, 5, 25), "H": 21, "T": 76.0, "N": 4},
                {"SiteName": "La-Z-Boy Jensen Beach", "LocalDate": date(2026, 5, 26), "H": 10, "T": 82.0, "N": 2}]
    raise AssertionError(sql)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(cdb, "_query", fake_query)


def test_reference_lists_values_and_details_per_sensor(db):
    ref = cdb.reference()
    assert ref["available"] and ref["sensors"] == 2 and ref["sites"] == 2
    assert ref["choices"]["Customer"] == ["La-Z-Boy"] and "Jensen Beach" in ref["choices"]["SiteName"]
    assert ref["by_sensor"][IDS[0].lower()]["SensorLocation"] == "DB lobby"
    assert ref["outside"][0]["days"] == 3


def test_reference_without_database(monkeypatch):
    def off(sql, *p):
        raise cdb.DbUnavailable("The history database is switched off ([history] enabled = false).")
    monkeypatch.setattr(cdb, "_query", off)
    ref = cdb.reference()
    assert ref == {"available": False, "message": "The history database is switched off ([history] enabled = false)."}


def test_database_fills_blanks_but_keeps_template_values(db, tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    src, tpl = fc.describe(s), fc.describe(t, with_lookups=True)
    m = fc.suggest_mapping(src, tpl, t)
    m["Address"] = {"mode": "empty"}
    m = cdb.fill_per_sensor(m, src, tpl, cdb.reference())
    assert m["Address"]["mode"] == "per_key" and m["Address"]["from_db"]
    assert m["Address"]["values"][IDS[0]] == "4360 NW Federal Highway" and m["Address"]["values"][IDS[1]] == ""
    assert m["Sensor location"]["values"][IDS[0]] == "1st Floor Lobby (channel 0)"     # the template's value stays


def test_outside_temperature_from_database(db, tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    rule = {"mode": "db_outside", "site_column": "Site", "date_column": "Date", "time_column": "Time"}
    m = cdb.prepare({"Outside Temperature ": rule}, s)
    res = fc.convert(s, t, m)
    col = res["columns"].index("Outside Temperature ")
    vals = [r[col] for r in res["rows"][:6]]
    # 25 May 09:14 -> hour 9 = 80.0; 21:14 -> 76.0; 26 May 09:14 -> no hour 9 -> day average 82.0; 27 May -> none
    assert vals == [80.0, 76.0, 82.0, 82.0, None, None]
    assert res["stats"]["Outside Temperature "]["missing"] == 4          # 27 May, both sensors


def test_suggests_database_outside_when_the_template_has_no_lookup(db, tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    src, tpl = fc.describe(s), fc.describe(t, with_lookups=True)
    tpl["lookups"] = []
    m = fc.suggest_mapping(src, tpl, t)
    m = cdb.suggest_outside(m, src, tpl, cdb.reference())
    assert m["Outside Temperature "] == {"mode": "db_outside", "site_column": "Site", "site": "",
                                         "date_column": "Date", "time_column": "Time"}


def test_save_converted_file_to_history(tmp_path, monkeypatch):
    fake = FakeDb()
    monkeypatch.setattr(hw, "_settings", lambda: HistorySettings(enabled=True, server="x", background=False))
    monkeypatch.setattr(hw, "_connect", fake.connect)
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    src, tpl = fc.describe(s), fc.describe(t, with_lookups=True)
    out = fc.write_xlsx(fc.convert(s, t, fc.suggest_mapping(src, tpl, t)), tmp_path / "c.xlsx", t)
    r = cdb.save_file(out, "c.xlsx")
    assert r["value_column"].startswith("AHU 1 (channel 0)") and len(r["sensors"]) == 2
    assert all(x["status"] == "saved" and x["readings"] == 6 for x in r["sensors"])
    sensors = fake.rows("ta.Sensor")
    assert [x["SensorExternalId"] for x in sensors] == IDS and sensors[0]["Customer"] == "La-Z-Boy"
    assert sensors[1]["SensorLocation"] == "2nd floor office (channel 0)"
    raw = fake.rows("ta.RawReading")
    assert len(raw) == 12 and all(x.get("OutsideTempText") not in (None, "") for x in raw)
    again = cdb.save_file(out, "c.xlsx")                                   # same file: not stored twice
    assert [x["status"] for x in again["sensors"]] == ["already in the database"] * 2 and len(fake.rows("ta.RawReading")) == 12


def test_save_needs_the_database(tmp_path, monkeypatch):
    monkeypatch.setattr(hw, "_settings", lambda: HistorySettings(enabled=False))
    with pytest.raises(cdb.DbUnavailable, match="switched off"):
        cdb.save_file(tmp_path / "x.xlsx", "x.xlsx")


def test_api_db_routes(tmp_path, monkeypatch):
    from app import create_app
    c = create_app().test_client()
    d = c.get("/api/converter/db").get_json()
    assert d["available"] is False                                         # switched off in the tests
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    tok = [c.post("/api/converter/inspect", data={"file": (open(p, "rb"), n), "role": r},
                  content_type="multipart/form-data").get_json()["token"]
           for p, n, r in ((s, "s.xlsx", "source"), (t, "t.xlsx", "template"))]
    sg = c.post("/api/converter/suggest", json={"source_token": tok[0], "template_token": tok[1]}).get_json()
    assert sg["db"]["available"] is False and sg["mapping"]["Customer"]["mode"] == "fixed"
    conv = c.post("/api/converter/convert", json={"source_token": tok[0], "template_token": tok[1],
                                                  "mapping": sg["mapping"], "filename": "c.xlsx"}).get_json()
    assert conv["value_columns"] and conv["value_columns"][0].startswith("AHU 1")
    r = c.post("/api/converter/save_db", json={"token": conv["token"], "filename": "c.xlsx"})
    assert r.status_code == 503 and "switched off" in r.get_json()["error"]
