"""Utility tab: File converter (services/file_converter.py, routes/converter.py)."""
import io
from datetime import datetime, time

import openpyxl
import pytest

from app.services import file_converter as fc
from app.services.data_loader import read_table

ENV = ["APP_MODE", "APP_PASSWORD", "APP_SECRET_KEY", "OPENAI_API_KEY", "APP_CONVERTER_FOLDER"]
IDS = ["0D67DB89-EC85-4B9B-86D5-25CD90B05CB3", "FFEF4075-E09F-48A4-B901-7A6A73CCA62B"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(tmp_path / "none.ini"))
    monkeypatch.setenv("APP_CONFIG", str(tmp_path / "none_shared.ini"))
    monkeypatch.setenv("APP_CONVERTER_FOLDER", str(tmp_path / "converted"))


def source_xlsx(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Site", "SensorCategory", "SensorID", "Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)"])
    ws.append([None, None, None, "MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit"])
    for k, sid in enumerate(IDS):
        for d in range(3):
            for h in (9, 21):
                dt = datetime(2026, 5, 25 + d, h, 14, 29)
                ws.append(["La-Z-Boy Jensen Beach", "AHU1 temperature", sid, datetime(2026, 5, 25 + d), time(h, 14, 29),
                           "America/New_York", int(dt.timestamp()), "Day" if h == 9 else "Night", 72.5 + k + d])
    wb.save(path)
    return path


def template_xlsx(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Customer", "Site", "Address", "Network Id", "SensorCategory", "Sensor location", "SensorID", "Date", "Time",
               "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)", "Outside Temperature "])
    ws.append([None] * 7 + ["MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit", "Fahrenheit"])
    for sid, loc in zip(IDS, ["1st Floor Lobby (channel 0)", "2nd floor office (channel 0)"]):
        ws.append(["La-Z-Boy", "La-Z-Boy Jensen Beach", "4360 NW Federal Highway", sid, "AHU1 temperature", loc, sid,
                   datetime(2026, 5, 25), time(11, 14, 29), "America/New_York", 1779722069, "Day", 73.7, 83.5])
    ref = wb.create_sheet("Daily Weather Reference")
    ref.append(["Date", "Historical daily temperature (°C)", "Daily temperature (°F)", "Matched transactions"])
    for d, c in ((25, 28.6), (26, 28.9), (27, 27.5)):
        ref.append([datetime(2026, 5, d), c, round(c * 9 / 5 + 32, 1), 10])
    ref.append(["Source: city-level weather, not an on-site sensor.", None, None, None])
    wb.save(path)
    return path


def test_read_file_finds_header_units_and_rows(tmp_path):
    f = fc.read_file(source_xlsx(tmp_path / "s.xlsx"))
    assert f["columns"][0] == "Site" and f["units"][3] == "MM/DD/YYYY" and len(f["rows"]) == 12


def test_suggested_mapping_and_conversion(tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    src, tpl = fc.describe(s), fc.describe(t, with_lookups=True)
    m = fc.suggest_mapping(src, tpl, t)
    assert m["Customer"] == {"mode": "fixed", "value": "La-Z-Boy"}            # one value in the template
    assert m["Site"]["mode"] == "source" and m["Network Id"] == {"mode": "source", "column": "SensorID"}
    assert m["Sensor location"]["mode"] == "per_key"                           # learnt per SensorID from the template
    assert m["Sensor location"]["values"][IDS[1]] == "2nd floor office (channel 0)"
    assert m["Outside Temperature "]["mode"] == "lookup" and m["Outside Temperature "]["value"] == "Daily temperature (°F)"
    res = fc.convert(s, t, m)
    assert len(res["rows"]) == 12 and res["units"][7] == "MM/DD/YYYY"
    row = dict(zip(res["columns"], res["rows"][0]))
    assert row["Customer"] == "La-Z-Boy" and row["Outside Temperature "] == 83.5 and row["Date"] == datetime(2026, 5, 25)
    assert res["stats"]["Outside Temperature "]["missing"] == 0


def test_rules_fixed_epoch_date_time_and_headers(tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    m = {"Customer": {"mode": "fixed", "value": "Acme"},
         "Timestamp (UTC)": {"mode": "epoch", "column": "Date", "time_column": "Time", "tz_column": "Timezone"},
         "Date": {"mode": "date", "column": "Date"}, "Time": {"mode": "time", "column": "Time"},
         "AHU 1 (channel 0)": {"mode": "source", "column": "AHU 1 (channel 0)"}}
    res = fc.convert(s, t, m, headers={"AHU 1 (channel 0)": "Sales floor #2 (channel 0)"}, units={"Customer": "name"})
    row = dict(zip(res["columns"], res["rows"][0]))
    expect = int(datetime(2026, 5, 25, 9, 14, 29).astimezone().timestamp())   # source built with local time
    src_epoch = fc.read_file(s)["rows"][0][6]
    assert row["Timestamp (UTC)"] == fc.epoch(datetime(2026, 5, 25), time(9, 14, 29), "America/New_York")
    assert row["Customer"] == "Acme" and row["Time"] == time(9, 14, 29) and "Sales floor #2 (channel 0)" in res["columns"]
    assert res["units"][0] == "name" and res["stats"]["Address"]["mode"] == "empty"
    assert fc.epoch("05/25/2026", "09:14:29", "America/New_York") == 1779714869 and expect and src_epoch


def test_bad_rules_give_messages(tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    with pytest.raises(fc.ConvertError, match="no column 'Nope'"):
        fc.convert(s, t, {"Site": {"mode": "source", "column": "Nope"}})
    with pytest.raises(fc.ConvertError, match="time zone"):
        fc.convert(s, t, {"Timestamp (UTC)": {"mode": "epoch", "column": "Date", "tz": "Mars/Base"}})


def test_written_file_opens_in_the_app(tmp_path):
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    src, tpl = fc.describe(s), fc.describe(t, with_lookups=True)
    res = fc.convert(s, t, fc.suggest_mapping(src, tpl, t))
    out = fc.write_xlsx(res, tmp_path / "o" / "result.xlsx", t)
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["Sheet", "Daily Weather Reference"] or wb.sheetnames[1] == "Daily Weather Reference"
    assert wb.worksheets[0]["H3"].number_format == "mm/dd/yyyy"
    df = read_table(str(out))
    assert len(df) == 12 and any("Outside Temperature" in str(c) for c in df.columns)


def test_csv_source(tmp_path):
    p = tmp_path / "s.csv"
    p.write_text("Date,Time,Value\n05/25/2026,11:14:29,73.5\n05/26/2026,11:29:02,74\n", encoding="utf-8")
    t = template_xlsx(tmp_path / "t.xlsx")
    res = fc.convert(p, t, {"Date": {"mode": "date", "column": "Date"}, "Time": {"mode": "time", "column": "Time"},
                            "AHU 1 (channel 0)": {"mode": "source", "column": "Value"},
                            "Outside Temperature ": {"mode": "lookup", "sheet": "Daily Weather Reference", "key": "Date",
                                                     "value": "Daily temperature (°F)", "match": "Date", "by_date": True}})
    row = dict(zip(res["columns"], res["rows"][1]))
    assert row["Date"] == datetime(2026, 5, 26) and row["AHU 1 (channel 0)"] == 74 and row["Outside Temperature "] == 84.0


def test_api_flow_save_download_and_open_in_analysis(tmp_path):
    from app import create_app
    c = create_app().test_client()
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    d1 = c.post("/api/converter/inspect", data={"file": (open(s, "rb"), "2_sensors.xlsx"), "role": "source"},
                content_type="multipart/form-data").get_json()
    d2 = c.post("/api/converter/inspect", data={"file": (open(t, "rb"), "template.xlsx"), "role": "template"},
                content_type="multipart/form-data").get_json()
    assert d1["row_count"] == 12 and d2["lookups"][0]["sheet"] == "Daily Weather Reference"
    body = {"source_token": d1["token"], "template_token": d2["token"]}
    m = c.post("/api/converter/suggest", json=body).get_json()["mapping"]
    pv = c.post("/api/converter/preview", json=dict(body, mapping=m, rows=3)).get_json()
    assert len(pv["rows"]) == 3 and pv["rows"][0][-1] == 83.5
    r = c.post("/api/converter/convert", json=dict(body, mapping=m, filename="out.xlsx"))
    d = r.get_json()
    assert r.status_code == 200, d
    assert d["rows"] == 12 and (tmp_path / "converted" / "out.xlsx").exists() and not d["missing"]
    again = c.post("/api/converter/convert", json=dict(body, mapping=m, filename="out.xlsx"))
    assert again.status_code == 409                                     # no silent overwrite
    assert c.post("/api/converter/convert", json=dict(body, mapping=m, filename="out.xlsx", overwrite=True)).status_code == 200
    dl = c.get(f"/api/converter/file/{d['token']}?name=out.xlsx")
    assert dl.status_code == 200 and dl.data[:2] == b"PK"
    u = c.post("/api/converter/use", json={"token": d["token"], "filename": "out.xlsx"}).get_json()
    assert u["row_count"] == 12 and u["filename"] == "out.xlsx" and u["group_combos"]
    assert c.post("/api/converter/sheet", json={"token": "../x.xlsx"}).status_code == 400


def test_server_mode_keeps_the_converter_folder(tmp_path, monkeypatch):
    from app import create_app
    app = create_app()
    app.config["APP_MODE"] = "server"
    with app.test_request_context():
        from app.routes import converter as cv
        assert str(cv.default_folder()) == str(tmp_path / "converted")
    assert fc.safe_name("..\\..\\evil.csv") == "evil.xlsx" and fc.safe_name("") == "converted.xlsx"


def test_empty_column_under_a_unit_still_reads_as_a_units_row(tmp_path):
    """A converted file whose Outside Temperature is still empty keeps its units row (data_loader)."""
    s, t = source_xlsx(tmp_path / "s.xlsx"), template_xlsx(tmp_path / "t.xlsx")
    src, tpl = fc.describe(s), fc.describe(t, with_lookups=True)
    m = fc.suggest_mapping(src, tpl, t)
    m["Outside Temperature "] = {"mode": "empty"}
    out = fc.write_xlsx(fc.convert(s, t, m), tmp_path / "e.xlsx", t, copy_sheets=False)
    df = read_table(str(out))
    assert len(df) == 12 and "AHU 1 (channel 0) [Fahrenheit]" in df.columns and df["Site"].notna().all()
