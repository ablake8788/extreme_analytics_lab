"""Files that stack several sites / sensors (Site | SensorCategory | SensorID | Date | Time | ...):
each analysis uses one site + sensor category, and the three columns reach the data listing."""
import io
import json
from datetime import datetime, timedelta

import openpyxl
import pytest

from app.services import data_loader as dl
from app.services import history_writer as hw

VALUE = "AHU 1 (channel 0)"


def _file(path):
    """Two sites, like the sample: Jensen Beach (per-reading SensorIDs) then Pickerington (one ID)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Site", "SensorCategory", "SensorID", "Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", VALUE])
    ws.append([None, None, None, "MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit"])
    t = datetime(2025, 8, 1, 6, 0)
    for i in range(60):                                  # Jensen Beach: 73-75 °F
        tt = t + timedelta(minutes=15 * i)
        ws.append(["La-Z-Boy Jensen Beach", "AHU1 temperature", f"0D67DB89-EC85-4B9B-86D5-25CD90B05C{i:02d}",
                   datetime(tt.year, tt.month, tt.day), tt.time(), "America/New_York",
                   int((tt + timedelta(hours=4)).timestamp()), "Day" if 7 <= tt.hour < 19 else "Night", 73 + (i % 5) * .5])
    t = datetime(2026, 10, 6, 6, 0)
    for i in range(80):                                  # Pickerington: 68-70 °F
        tt = t + timedelta(minutes=15 * i)
        ws.append(["La-Z-Boy Pickerington", "AHU1 temperature", "8F21C6D0-11AA-4C3B-9E77-0A1B2CCCA62B",
                   datetime(tt.year, tt.month, tt.day), tt.time(), "America/New_York",
                   int((tt + timedelta(hours=4)).timestamp()), "Day" if 7 <= tt.hour < 19 else "Night", 68 + (i % 5) * .5])
    wb.save(path)
    return path


@pytest.fixture
def stacked(tmp_path):
    return str(_file(tmp_path / "stacked.xlsx"))


def _value_col(df):
    return next(c for c in df.columns if c.startswith(VALUE))


def test_groups_and_filtered_series(stacked):
    df = dl.read_table(stacked)
    assert dl.group_columns(df) == ["Site", "SensorCategory"]
    assert dl.info_columns(df) == ["Site", "SensorCategory", "SensorID"]
    g = dl.group_values(df)
    assert [v["value"] for v in g[0]["values"]] == ["La-Z-Boy Jensen Beach", "La-Z-Boy Pickerington"]
    assert [c["count"] for c in dl.group_combos(df)] == [60, 80]

    ts, vals = dl.extract_series(df, None, _value_col(df), filters={"Site": "La-Z-Boy Pickerington", "SensorCategory": "AHU1 temperature"})
    assert len(vals) == 80 and min(vals) >= 68 and max(vals) <= 70 and ts[0].year == 2026
    ex = dl.last_extras()
    assert list(ex) == ["Site", "SensorCategory", "SensorID", "Day/Night"] and set(ex["Site"]) == {"La-Z-Boy Pickerington"}
    assert dl.last_categories() == ["Day/Night"]                      # only Day/Night gets filter buttons
    assert len((dl.last_meta() or {})["source_rows"]) == 80

    first, last, n = dl.time_range(df, None, {"Site": "La-Z-Boy Jensen Beach"})
    assert n == 60 and first.year == 2025 and last.year == 2025
    with pytest.raises(dl.DataLoadError, match="Site = Nowhere"):
        dl.extract_series(df, None, _value_col(df), filters={"Site": "Nowhere"})
    _, all_vals = dl.extract_series(df, None, _value_col(df), filters={"Site": "All", "Unknown": "x"})
    assert len(all_vals) == 140                                        # "All" / unknown columns: no filter


def test_files_without_these_columns_are_unchanged(tmp_path):
    p = tmp_path / "plain.csv"
    p.write_text("Timestamp,Category,Value\n" + "".join(f"2025-01-01 {h:02d}:00,{'A' if h % 2 else 'B'},{h}\n" for h in range(20)))
    df = dl.read_table(str(p))
    assert dl.group_columns(df) == [] and dl.info_columns(df) == []
    dl.extract_series(df, "Timestamp", "Value")
    assert dl.last_categories() == ["Category"] and list(dl.last_extras()) == ["Category"]


def test_upload_analyze_and_listing_columns(stacked):
    from app import create_app
    c = create_app().test_client()
    with open(stacked, "rb") as f:
        up = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "La-Z-Boy_stacked.xlsx")},
                    content_type="multipart/form-data").get_json()
    assert [g["column"] for g in up["groups"]] == ["Site", "SensorCategory"] and len(up["group_combos"]) == 2
    value = next(col for col in up["columns"] if col.startswith(VALUE))
    base = {"token": up["token"], "value_column": value, "window": 12}
    d = c.post("/api/analyze", json=dict(base, filters={"Site": "La-Z-Boy Jensen Beach", "SensorCategory": "AHU1 temperature"})).get_json()
    assert d["summary"]["row_count"] == 60
    assert d["info_columns"] == ["Site", "SensorCategory", "SensorID"] and d["category_columns"] == ["Day/Night"]
    r0 = d["rows"][0]
    assert r0["Site"] == "La-Z-Boy Jensen Beach" and r0["SensorID"].endswith("05C00") and r0["SensorCategory"] == "AHU1 temperature"
    d2 = c.post("/api/analyze", json=dict(base, filters={"Site": "La-Z-Boy Pickerington"})).get_json()
    assert d2["summary"]["row_count"] == 80 and {r["Site"] for r in d2["rows"]} == {"La-Z-Boy Pickerington"}
    tr = c.get("/api/time_range", query_string={"token": up["token"], "filters": json.dumps({"Site": "La-Z-Boy Pickerington"})}).get_json()
    assert tr["count"] == 80 and tr["start"].startswith("2026-10-06")
    rep = c.post("/api/report", json=dict(base, filters={"Site": "La-Z-Boy Pickerington"})).get_json()
    assert rep["summary"]["row_count"] == 80
    g = c.get("/api/groups", query_string={"token": up["token"]}).get_json()
    assert g["groups"][0]["values"][1] == {"value": "La-Z-Boy Pickerington", "count": 80}


def test_history_uses_the_file_site_and_filters_raw_readings(stacked, tmp_path):
    assert hw._file_site({"Site": ["La-Z-Boy Pickerington"] * 3, "SensorID": ["a", "b", "c"]}) == "La-Z-Boy Pickerington"
    assert hw._file_site({"Site": ["A", "B"]}) is None and hw._file_site(None) is None
    job = hw._Job(settings=None, run_id=1, source_file_id=5, load_raw=True, path=tmp_path / "stacked.xlsx", sheet="",
                  timestamp_column=None, value_column=_value_col(dl.read_table(stacked)), table=None, day_night=None,
                  gaps=None, file_label="x", filters={"Site": "La-Z-Boy Jensen Beach"})
    rows = hw.raw_rows(job)
    assert len(rows) == 60 and rows[0][2].startswith("2025-08-01")


def test_sensor_saved_under_the_file_site():
    """An uploaded file with a Site column: the sensor is looked up / created under that site."""
    calls = []

    class Cur:
        def __init__(self):
            self.next = None

        def execute(self, sql, *p):
            calls.append((sql, p))
            if sql.startswith("SELECT SiteId FROM ta.Site"):
                self.next = None
            elif "INSERT INTO ta.Site" in sql:
                self.next = 9
            elif sql.startswith("SELECT SensorId FROM ta.Sensor WHERE SiteId"):
                self.next = None
            elif "INSERT INTO ta.Sensor" in sql:
                self.next = 21

        def fetchone(self):
            return (self.next,) if self.next is not None else None

    class S:
        default_site = "Uploaded files"

    sid = hw._sensor_id(Cur(), S(), "AHU 1 (channel 0) [Fahrenheit]", {"type": "Upload", "site_name": "La-Z-Boy Pickerington"}, "America/New_York")
    assert sid == 21
    site_insert = next(p for sql, p in calls if "INSERT INTO ta.Site" in sql)
    assert site_insert[0] == "La-Z-Boy Pickerington"
    assert not any("TOP (1) SensorId" in sql for sql, _ in calls)          # not "any site with this channel"
    sensor_insert = next(p for sql, p in calls if "INSERT INTO ta.Sensor" in sql)
    assert sensor_insert[0] == 9


def test_all_sites_each_analysed_on_its_own(stacked):
    """All sites: both sites in one request, but each with its own baseline - never mixed."""
    from app import create_app
    from app.routes.api import params_from
    from app.services.extreme_change_engine import run_analysis
    df = dl.read_table(stacked)
    value = _value_col(df)
    ts, vals = dl.extract_series(df, None, value, filters={"Site": dl.ALL, "SensorCategory": "AHU1 temperature"})
    groups = dl.last_series_groups()
    assert len(vals) == 140 and groups[:60] == ["La-Z-Boy Jensen Beach"] * 60 and groups[60:] == ["La-Z-Boy Pickerington"] * 80
    assert "Site" in dl.last_categories()                                   # Site filter in the listing

    c = create_app().test_client()
    with open(stacked, "rb") as f:
        up = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "stacked.xlsx")}, content_type="multipart/form-data").get_json()
    base = {"token": up["token"], "value_column": value, "window": 12}
    d = c.post("/api/analyze", json=dict(base, filters={"Site": dl.ALL})).get_json()
    assert d["summary"]["row_count"] == 140 and [g["readings"] for g in d["summary"]["groups"]] == [60, 80]
    assert "Site" in d["category_columns"] and d["info_columns"] == ["SensorCategory", "SensorID"]
    assert [r["Site"] for r in d["rows"][59:61]] == ["La-Z-Boy Jensen Beach", "La-Z-Boy Pickerington"]

    # the Pickerington part equals Pickerington analysed alone (Jensen Beach never enters its baseline)
    e, ch, w = params_from(base)
    alone = run_analysis(ts[60:], vals[60:], e, ch, w)
    both = d["rows"][60:]
    assert [round(r["UpperLimit"], 9) if r["UpperLimit"] is not None else None for r in both] == \
        [None if pd_isna(x) else round(x, 9) for x in alone.table["UpperLimit"]]
    single = c.post("/api/analyze", json=dict(base, filters={"Site": "La-Z-Boy Pickerington"})).get_json()
    assert sum(bool(r["ExtremeFlag"]) for r in both) == sum(bool(r["ExtremeFlag"]) for r in single["rows"])

    rep = c.post("/api/report", json=dict(base, filters={"Site": dl.ALL})).get_json()
    assert rep["summary"]["row_count"] == 140
    h = c.post("/api/history/save-analysis", json=dict(base, filters={"Site": dl.ALL}))
    assert h.status_code in (400, 502)                                       # one site per history run (or history off)


def pd_isna(x):
    import math
    return x is None or (isinstance(x, float) and math.isnan(x))


def test_charts_name_each_site_and_sensor(stacked):
    """summary.series + table.attrs say which site / SensorID each block is; the report chart
    draws one coloured line per block (2D and 3D)."""
    from app import create_app
    from app.services import charts3d, report_generator as rg
    c = create_app().test_client()
    with open(stacked, "rb") as f:
        up = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "stacked.xlsx")}, content_type="multipart/form-data").get_json()
    value = next(col for col in up["columns"] if col.startswith(VALUE))
    base = {"token": up["token"], "value_column": value, "window": 12}
    d = c.post("/api/analyze", json=dict(base, filters={"Site": dl.ALL})).get_json()
    s = d["summary"]["series"]
    assert [x["group"] for x in s] == ["La-Z-Boy Jensen Beach", "La-Z-Boy Pickerington"]
    assert s[0]["sensor_id"] == "60 sensor IDs" and s[1]["sensor_id"] == "8F21C6D0-11AA-4C3B-9E77-0A1B2CCCA62B"
    assert [x["row_count"] for x in s] == [60, 80]
    one = c.post("/api/analyze", json=dict(base, filters={"Site": "La-Z-Boy Pickerington"})).get_json()
    assert one["summary"]["series"][0]["sensor_id"] == "8F21C6D0-11AA-4C3B-9E77-0A1B2CCCA62B"

    # the chart blocks, from the result table the reports draw
    from app.routes import api
    df = dl.read_table(stacked)
    ts, vals = dl.extract_series(df, None, value, filters={"Site": dl.ALL})
    e, ch, w = api.params_from(base)
    r = api.run_analysis(ts, vals, e, ch, w)
    blocks = rg.series_blocks(r.table)
    assert [(a, b) for a, b, _, _ in blocks] == [(0, 60), (60, 140)]
    assert "SensorID 8F21C6D0" in blocks[1][2] and blocks[0][3] != blocks[1][3]
    assert charts3d.analysis_chart(r.table, value, e)[:4] == b"\x89PNG"
    assert rg.render_chart_png(r.table, value, e)[:4] == b"\x89PNG"
    assert rg.series_blocks(r.table.iloc[:10]) == []                     # a cut table: plain single line


def test_report_charts_split_results_files_by_site(stacked):
    """AI / Excel reports read a results file with Site + SensorID columns (rows may be sorted by
    time, which mixes the sites): each sensor gets its own colour and its SensorID in the label."""
    import numpy as np
    import pandas as pd
    from app.services import charts3d, report_generator as rg
    from app.routes import api
    df = dl.read_table(stacked)
    value = _value_col(df)
    ts, vals = dl.extract_series(df, None, value, filters={"Site": dl.ALL})
    r = api.run_analysis(ts, vals, *api.params_from({"value_column": value, "window": 12}))
    ex = dl.last_extras()
    t = r.table.loc[:, ~r.table.columns.duplicated(keep="last")].copy()   # as the page sends it
    for col in ("Site", "SensorCategory", "SensorID"):
        t[col] = ex[col]                                     # what the results file / listing export holds
    t = t.sample(frac=1, random_state=1).reset_index(drop=True)           # any row order
    ser = rg.frame_series(t)
    assert [lab.split(" · ")[0] for lab, _, _ in ser] == list(dict.fromkeys(t["Site"]))
    lab = dict((l.split(" · ")[0], l) for l, _, _ in ser)
    assert lab["La-Z-Boy Pickerington"].endswith("SensorID 8F21C6D0-11AA-4C3B-9E77-0A1B2CCCA62B")
    assert lab["La-Z-Boy Jensen Beach"].endswith("60 sensor IDs") and len({c for _, c, _ in ser}) == 2
    assert sum(int(m.sum()) for _, _, m in ser) == len(t)
    assert rg.frame_series(t.drop(columns=["Site", "SensorID"])) == []

    # the three time-series charts of the AI reports draw with these columns
    d = t.sort_values("Timestamp").reset_index(drop=True)
    d["Timestamp"] = pd.to_datetime(d["Timestamp"])
    for col in ("ExtremeFlag", "ConfirmedShiftFlag"):
        d[col] = d[col].astype(bool)
    f = {"daily_cycle": {"hourly": [{"hour": h, "typical": 70.0} for h in range(24)]}, "abnormalities": [], "data_gaps": [],
         "location": "La-Z-Boy", "period_start": str(d.Timestamp.min()), "period_end": str(d.Timestamp.max()), "interval_minutes": 15}
    assert charts3d.period_overview(d, f, "°F")[:4] == b"\x89PNG"
    from app.services.report_xlsx import find_gaps, normalize
    x = normalize(t)                                         # exactly what the Excel report draws from
    gaps = find_gaps(x, 15.0)
    assert charts3d.daily_overview(x, gaps, unit="°F")[:4] == b"\x89PNG"
    assert charts3d.month_detail(x[x.Timestamp.dt.year == 2026], gaps, title="Oct 2026", unit="°F")[:4] == b"\x89PNG"


def test_save_to_history_all_sites_saves_one_run_per_site(stacked, monkeypatch):
    from app import create_app
    from app.services import history_writer as hw2
    saved = []

    def fake_save(path, data, result, *a, **k):
        saved.append((data["filters"], (result.summary.get("series") or [{}])[0], len(result.table)))
        return {"run_id": 40 + len(saved), "status": "saving"}
    monkeypatch.setattr(hw2, "is_enabled", lambda: True)
    monkeypatch.setattr(hw2, "save_analysis", fake_save)
    c = create_app().test_client()
    with open(stacked, "rb") as f:
        up = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "stacked.xlsx")}, content_type="multipart/form-data").get_json()
    value = next(col for col in up["columns"] if col.startswith(VALUE))
    base = {"token": up["token"], "value_column": value, "window": 12}
    h = c.post("/api/history/save-analysis", json=dict(base, filters={"Site": dl.ALL, "SensorCategory": "AHU1 temperature"})).get_json()["history"]
    assert h["run_ids"] == [41, 42] and h["run_id"] == 41
    assert [r["label"] for r in h["runs"]] == ["La-Z-Boy Jensen Beach - AHU1 temperature", "La-Z-Boy Pickerington - AHU1 temperature"]
    assert [x[0]["Site"] for x in saved] == ["La-Z-Boy Jensen Beach", "La-Z-Boy Pickerington"]
    assert [x[2] for x in saved] == [60, 80]                              # each run: its own site only
    assert saved[1][1]["sensor_id"] == "8F21C6D0-11AA-4C3B-9E77-0A1B2CCCA62B"   # kept in the run's SummaryJson
    one = c.post("/api/history/save-analysis", json=dict(base, filters={"Site": "La-Z-Boy Pickerington"})).get_json()["history"]
    assert one["run_id"] == 43 and "runs" not in one


def test_history_report_names_the_sensor_in_its_colour(monkeypatch):
    import json as _json
    from tests.test_history_reader import FakeDb
    from app.services import history_reader as hr, report_generator as rg
    f = FakeDb()
    summary = dict(f.res.summary, series=[{"group": "La-Z-Boy Pickerington", "sensor_id": "FFEF4075", "row_count": 1}])
    orig = f.query

    def q(sql, *p):
        rows = orig(sql, *p)
        if "WHERE ar.AnalysisRunId = ?" in sql:
            for r in rows:
                r["SummaryJson"] = _json.dumps(summary, default=str); r["SiteName"] = "La-Z-Boy Pickerington"
        return rows
    monkeypatch.setattr(hr, "_query", q)
    rep = hr.build_report(7, color_index=1)
    assert rep["run"]["sensor_id"] == "FFEF4075" and rep["run"]["color"] == rg.SERIES_COLORS[1]
    blocks = rg.series_blocks(rep["table"])
    assert blocks == [(0, len(rep["table"]), "La-Z-Boy Pickerington · SensorID FFEF4075", rg.SERIES_COLORS[1])]


def test_due_diligence_and_evaluation_check_each_sensor_on_its_own(stacked):
    """All sites: the independent recalculation, data checks and scores run per sensor (as analysed),
    so two sensors never show up as calculation differences or duplicate timestamps."""
    from app.routes import api
    from app.services.app_evaluation import evaluate
    from app.services.due_diligence import build_due_diligence
    from app.services.extreme_change_engine import split_by_group
    df = dl.read_table(stacked)
    value = _value_col(df)
    ts, vals = dl.extract_series(df, None, value, filters={"Site": dl.ALL})
    e, ch, w = api.params_from({"value_column": value, "window": 12})
    r = api.run_analysis(ts, vals, e, ch, w)
    parts = split_by_group(ts, vals, r)
    assert [len(p[2]) for p in parts] == [60, 80] and "SensorID 8F21C6D0" in parts[1][0]
    _, dd = build_due_diligence(ts, vals, r, e, ch, w, units="°F")
    assert dd["calculations_ok"] and dd["differences"] == 0
    assert not any("uplicate" in f["title"] for f in dd["findings_list"])
    m = evaluate(ts, vals, r, e, ch, w, "°F")
    assert m["scores"]["Calculation accuracy"][0] == 10 and len(m["per_sensor"]) == 2
    assert m["readings"] == len(r.table) and "La-Z-Boy Jensen Beach" in m["scores"]["Forecasting"][1]
    # one site: unchanged single evaluation
    ts1, v1 = dl.extract_series(df, None, value, filters={"Site": "La-Z-Boy Pickerington"})
    r1 = api.run_analysis(ts1, v1, e, ch, w)
    assert split_by_group(ts1, v1, r1) == [] and "per_sensor" not in evaluate(ts1, v1, r1, e, ch, w, "°F")


def test_history_summary_chart_has_every_sensor_in_run_order(monkeypatch):
    import json as _json
    from tests.test_history_reader import FakeDb
    from app.services import history_reader as hr, report_generator as rg
    f = FakeDb()
    sites = {13: ("La-Z-Boy Pickerington", "FFEF4075"), 14: ("La-Z-Boy Jensen Beach", "0D67DB89")}
    orig = f.query

    def q(sql, *p):
        if "WHERE ar.AnalysisRunId = ?" in sql:
            rid = p[0]
            rows = orig(sql, 7)
            for r in rows:
                r.update(AnalysisRunId=rid, SiteName=sites[rid][0],
                         SummaryJson=_json.dumps({"series": [{"group": sites[rid][0], "sensor_id": sites[rid][1]}]}))
            return rows
        return orig(sql, *((7,) + p[1:])) if "FROM ta.AnalysisResult" in sql else orig(sql, *p)
    monkeypatch.setattr(hr, "_query", q)
    calls = []
    real = rg.render_chart_png
    monkeypatch.setattr(rg, "render_chart_png", lambda t, v, e: calls.append(rg.series_blocks(t)) or real(t, v, e))
    out = hr.summary_chart([14, 13])
    assert [g["run_id"] for g in out["runs"]] == [13, 14]                     # run-number order
    assert [g["color"] for g in out["runs"]] == rg.SERIES_COLORS[:2]          # 13 blue, 14 green
    assert [b[2] for b in calls[0]] == ["La-Z-Boy Pickerington · SensorID FFEF4075", "La-Z-Boy Jensen Beach · SensorID 0D67DB89"]
    assert out["chart_png"][:4] == b"\x89PNG"
    import pytest as _pt
    with _pt.raises(hr.HistoryReadError):
        hr.summary_chart([13])


def test_history_summary_rows_put_every_sensor_on_one_time_line():
    import pandas as pd
    from app.services import history_reader as hr
    t1 = pd.DataFrame({"Timestamp": pd.date_range("2025-01-01 00:02", periods=8, freq="15min"), "Value": range(8),
                       "ExtremeFlag": [False] * 7 + [True], "State": ["Normal"] * 7 + ["Persistent"]})
    t2 = pd.DataFrame({"Timestamp": pd.date_range("2025-01-01 00:31", periods=8, freq="15min"), "Value": [50.0] * 8,
                       "ExtremeFlag": [True] + [False] * 7, "State": ["Extreme triggered"] + ["Normal"] * 7})
    rows, series = hr._combined_rows([t1, t2], [{"group": "Pickerington", "color": "#1f6feb", "run_id": 13, "sensor_id": "FF"},
                                                {"group": "Jensen Beach", "color": "#0ca678", "run_id": 14, "sensor_id": "0D"}])
    assert [s["value"] for s in series] == ["Value (Pickerington)", "Value (Jensen Beach)"]
    times = [r["Timestamp"] for r in rows]
    assert times == sorted(times) and len(rows) == 10                  # 15-minute grid, both runs on it
    both = [r for r in rows if r["Value (Pickerington)"] is not None and r["Value (Jensen Beach)"] is not None]
    assert len(both) == 6
    assert rows[2]["ExtremeFlag"] and rows[2]["State"] == "Extreme triggered"   # Jensen Beach's first reading (00:30)
    assert rows[7]["State"] == "Persistent"                                      # Pickerington's last (01:45)


# ------------------------------------------------------------------ SensorID dropdown
def _sensor_file(path, sensors):
    """sensors: [(site, sensor_id, rows, base value)] - each SensorID on many readings."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Site", "SensorCategory", "SensorID", "Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", VALUE])
    t0 = datetime(2026, 4, 1, 6, 0)
    for site, sid, n, base in sensors:
        for i in range(n):
            tt = t0 + timedelta(minutes=15 * i)
            ws.append([site, "AHU1 temperature", sid, datetime(tt.year, tt.month, tt.day), tt.time(), "America/New_York",
                       int((tt + timedelta(hours=4)).timestamp()), "Day" if 7 <= tt.hour < 19 else "Night", base + (i % 5) * .5])
    wb.save(path)
    return str(path)


PICK, JENSEN = "FFEF4075-E09F-48A4-B901-7A6A73CCA62B", "0D67DB89-EC85-4B9B-86D5-25CD90B05CB3"


def test_sensor_id_gets_a_dropdown_when_it_names_sensors(tmp_path):
    df = dl.read_table(_sensor_file(tmp_path / "two.xlsx", [("La-Z-Boy Pickerington", PICK, 80, 68),
                                                              ("La-Z-Boy Jensen Beach", JENSEN, 60, 73)]))
    assert dl.group_columns(df) == ["Site", "SensorCategory", "SensorID"]
    combos = dl.group_combos(df)
    assert [c["values"]["SensorID"] for c in combos] == [PICK, JENSEN] and [c["count"] for c in combos] == [80, 60]
    # one sensor: only its readings
    _, vals = dl.extract_series(df, None, _value_col(df), filters={"Site": dl.ALL, "SensorCategory": "AHU1 temperature", "SensorID": JENSEN})
    assert len(vals) == 60 and min(vals) >= 73
    # All sites + All sensors: one series per site, still named by the site (the ID is shown next to it)
    _, vals = dl.extract_series(df, None, _value_col(df), filters={"Site": dl.ALL, "SensorCategory": "AHU1 temperature", "SensorID": dl.ALL})
    assert len(vals) == 140 and list(dict.fromkeys(dl.last_series_groups())) == ["La-Z-Boy Pickerington", "La-Z-Boy Jensen Beach"]
    assert "SensorID" not in dl.last_categories()                    # no GUID filter buttons in the listing


def test_two_sensors_at_one_site_are_analysed_separately(tmp_path):
    other = "11111111-2222-3333-4444-555555555555"
    df = dl.read_table(_sensor_file(tmp_path / "one_site.xlsx", [("La-Z-Boy Pickerington", PICK, 50, 68),
                                                                   ("La-Z-Boy Pickerington", other, 40, 80)]))
    assert dl.group_columns(df) == ["Site", "SensorCategory", "SensorID"]
    _, vals = dl.extract_series(df, None, _value_col(df), filters={"Site": "La-Z-Boy Pickerington", "SensorCategory": "AHU1 temperature", "SensorID": dl.ALL})
    assert list(dict.fromkeys(dl.last_series_groups())) == [f"La-Z-Boy Pickerington - {PICK}", f"La-Z-Boy Pickerington - {other}"]
    _, vals = dl.extract_series(df, None, _value_col(df), filters={"Site": "La-Z-Boy Pickerington", "SensorID": other})
    assert len(vals) == 40 and min(vals) >= 80


def test_two_sensors_one_site_through_the_api(tmp_path):
    from app import create_app
    other = "11111111-2222-3333-4444-555555555555"
    path = _sensor_file(tmp_path / "one_site_api.xlsx", [("La-Z-Boy Pickerington", PICK, 50, 68), ("La-Z-Boy Pickerington", other, 40, 80)])
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()
    with open(path, "rb") as fh:
        up = c.post("/api/upload", data={"file": (fh, "one_site.xlsx")}, content_type="multipart/form-data").get_json()
    assert [g["column"] for g in up["groups"]] == ["Site", "SensorCategory", "SensorID"]
    col = next(x for x in up["columns"] if x.startswith(VALUE))
    body = {"token": up["token"], "sheet": (up.get("sheets") or [""])[0], "value_column": col,
            "filters": {"Site": "La-Z-Boy Pickerington", "SensorCategory": "AHU1 temperature", "SensorID": dl.ALL}}
    r = c.post("/api/analyze", json=body)
    d = r.get_json()
    assert r.status_code == 200, d
    series = d["summary"]["series"]
    assert [(s["group"], s["sensor_id"]) for s in series] == [("La-Z-Boy Pickerington", PICK), ("La-Z-Boy Pickerington", other)]
    assert [s["row_count"] for s in series] == [50, 40]


def test_per_reading_ids_stay_shown_only(tmp_path):
    p = tmp_path / "ids.csv"
    p.write_text("Site,SensorID,Timestamp,Value\n" + "".join(f"A,ID-{i:04d},2025-01-01 {i % 24:02d}:00,{i}\n" for i in range(40)))
    df = dl.read_table(str(p))
    assert dl.group_columns(df) == ["Site"] and dl.info_columns(df) == ["Site", "SensorID"]


def test_customer_address_network_and_location_get_dropdowns(tmp_path):
    """The modified export: Customer | Site | Address | Network Id | SensorCategory | Sensor location | SensorID."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Customer", "Site", "Address", "Network Id", "SensorCategory", "Sensor location", "SensorID",
               "Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", VALUE, "Outside Temperature "])
    ws.append([None] * 7 + ["MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit", "Fahrenheit"])
    t0 = datetime(2026, 5, 25, 6, 0)
    for site, room, sid, n, base in [("La-Z-Boy Jensen Beach", "1st Floor Lobby", JENSEN, 60, 73),
                                     ("La-Z-Boy Pickerington", "2nd Floor office", PICK, 50, 68)]:
        for i in range(n):
            tt = t0 + timedelta(minutes=15 * i)
            ws.append(["La-Z-Boy", site, room, sid, "AHU1 temperature", room, sid, datetime(tt.year, tt.month, tt.day), tt.time(),
                       "America/New_York", int((tt + timedelta(hours=4)).timestamp()), "Day", base + (i % 5) * .5,
                       80.0 if i < 5 and site.endswith("Beach") else None])
    p = tmp_path / "modified.xlsx"
    wb.save(p)
    df = dl.read_table(str(p))
    assert dl.group_columns(df) == ["Customer", "Site", "Address", "Network Id", "SensorCategory", "Sensor location", "SensorID"]
    assert [v["value"] for v in dl.group_values(df)[2]["values"]] == ["1st Floor Lobby", "2nd Floor office"]   # from the file
    col = _value_col(df)
    _, vals = dl.extract_series(df, None, col, filters={"Sensor location": "2nd Floor office"})
    assert len(vals) == 50 and min(vals) >= 68
    every = {g: dl.ALL for g in ("Site", "Address", "Network Id", "Sensor location", "SensorID")}
    _, vals = dl.extract_series(df, None, col, filters=dict(every, Customer="La-Z-Boy"))
    assert len(vals) == 110
    assert list(dict.fromkeys(dl.last_series_groups())) == ["La-Z-Boy Jensen Beach", "La-Z-Boy Pickerington"]   # named by site only
    assert dl.last_categories() == ["Site"]                     # Address, Network Id, location: no filter buttons
    out = next(c for c in df.columns if str(c).startswith("Outside Temperature"))
    assert out not in dl.group_columns(df)                       # a measurement: a Value column, not a dropdown


def test_dates_stored_as_excel_numbers_are_read_as_dates():
    """Rows whose Date / Time lost their format in Excel (46181 and 0.70934) keep their real time."""
    from app.services.data_loader import _combine_date_time
    import datetime as _d
    import pandas as pd
    dates = pd.Series([datetime(2026, 6, 8), 46181, 46182], dtype=object)
    times = pd.Series([_d.time(16, 46, 0), 0.7093402777777778, 0.5], dtype=object)
    out = list(_combine_date_time(dates, times))
    assert [t.strftime("%Y-%m-%d %H:%M:%S") for t in out] == ["2026-06-08 16:46:00", "2026-06-08 17:01:27", "2026-06-09 12:00:00"]


def test_outside_temperature_goes_with_the_readings_and_onto_the_charts(tmp_path):
    from app import create_app
    from app.services import report_generator as rg, charts3d
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Site", "SensorID", "Date", "Time", "Timezone", "Timestamp (UTC)", VALUE, "Outside Temperature "])
    ws.append([None, None, "MM/DD/YYYY", "hh:mm:ss", None, "seconds", "Fahrenheit", "Fahrenheit"])
    t0 = datetime(2026, 5, 25, 6, 0)
    for i in range(120):
        tt = t0 + timedelta(minutes=15 * i)
        ws.append(["La-Z-Boy Jensen Beach", JENSEN, datetime(tt.year, tt.month, tt.day), tt.time(), "America/New_York",
                   int((tt + timedelta(hours=4)).timestamp()), 73 + (i % 7) * .4, (80 + (i % 9)) if i % 10 else None])
    p = tmp_path / "outside.xlsx"
    wb.save(p)
    df = dl.read_table(str(p))
    col = _value_col(df)
    ref = dl.reference_column(df, col)
    assert ref and ref.startswith("Outside Temperature") and ref not in dl.group_columns(df)
    assert dl.reference_column(df, ref) is None                      # analysing it: nothing to draw beside it
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()
    with open(p, "rb") as fh:
        up = c.post("/api/upload", data={"file": (fh, "outside.xlsx")}, content_type="multipart/form-data").get_json()
    d = c.post("/api/analyze", json={"token": up["token"], "sheet": (up.get("sheets") or [""])[0], "value_column": col}).get_json()
    assert d["reference_column"] == ref
    vals = [r[ref] for r in d["rows"]]
    assert sum(v is None for v in vals) == 12 and all(isinstance(v, float) for v in vals if v is not None)
    # report charts: the table carries the outside temperature
    with app.test_request_context():
        from app.routes import api
        from app.services import extreme_change_engine as E
        ts, vs = dl.extract_series(df, None, col)
        res = api.run_analysis(ts, vs, E.ExtremeParams(), E.ChangeParams(), E.MaterialityWeights())
        assert res.table.attrs["reference"]["label"] == ref
        label, line, same = rg.reference_series(res.table, col)
        assert same and len(line) == len(res.table) and not any(map(lambda x: x != x, line[1:-1]))   # gaps bridged
        assert rg.render_chart_png(res.table, col, E.ExtremeParams())[:4] == b"\x89PNG"
    rep = c.post("/api/report", json={"token": up["token"], "sheet": (up.get("sheets") or [""])[0], "value_column": col}).get_json()
    assert "## 2b. Outside temperature" in rep["markdown"] and "Avg gap" in rep["markdown"]
    rows = [{"Timestamp": r["Timestamp"], "Value": r["Value"], "State": r.get("State"), "Outside": r[ref]} for r in d["rows"]]
    r = c.post("/api/chart3d", json={"rows": rows, "title": "t", "outside_label": ref})
    assert r.status_code == 200 and r.data[:4] == b"\x89PNG"


def test_outside_temperature_in_the_ai_and_excel_report_charts():
    """Results file rows (as the app saves them) with an outside temperature column: every report
    chart that draws readings over time also draws it (2D and 3D), and the facts carry it."""
    import numpy as np
    import pandas as pd
    from app.services import charts3d, report_docx, report_xlsx, report_xlsx_charts as xc
    from app.services.report_generator import frame_reference, reference_traces
    from app.services.results_facts import compute_facts, prepare
    ts = pd.date_range("2026-05-25 06:00", periods=96 * 4, freq="15min")
    raw = pd.DataFrame({"Timestamp": ts, "Value": 74 + 3 * np.sin(np.arange(len(ts)) / 15),
                        "Site": ["La-Z-Boy Jensen Beach"] * len(ts), "SensorID": [JENSEN] * len(ts),
                        "Outside Temperature [Fahrenheit]": [82.0 + (i % 9) if i % 6 else None for i in range(len(ts))],
                        "UpperLimit": 78.0, "LowerLimit": 70.0, "MovingAverage": 74.0, "State": "Normal",
                        "ExtremeFlag": False, "ConfirmedShiftFlag": False, "ExtremeDirection": "none"})
    assert frame_reference(raw) == "Outside Temperature [Fahrenheit]"
    ref, traces = reference_traces(raw, raw["Timestamp"].to_numpy())
    assert len(traces) == 1 and np.isfinite(traces[0][2][1:-1]).all()
    f = compute_facts(raw, location="Test", units="Fahrenheit")
    out = f["outside_temperature"]
    assert out["column"] == ref and len(out["hourly"]) == 24 and out["readings_with_value"] == len(ts) - len(ts) // 6
    assert out["gap_mean"] > 0 and out["outside_warmer_pct"] == 100
    d, dn = prepare(raw), report_xlsx.normalize(raw)
    gaps = report_xlsx.find_gaps(dn, 15.0)
    was = charts3d.enabled
    try:
        for on in (True, False):
            charts3d.enabled = (lambda: True) if on else (lambda: False)
            for png in (report_docx._chart_daily(f, "Fahrenheit"), report_docx._chart_overview(d, f, "Fahrenheit"),
                        xc.daily_overview(dn, gaps, unit="Fahrenheit"), xc.month_detail(dn, gaps, title="May", unit="Fahrenheit")):
                assert png[:4] == b"\x89PNG"
    finally:
        charts3d.enabled = was



def test_outside_temperature_stays_aligned_when_readings_are_removed():
    """Max time gap removes readings from the table: the outside temperature must still line up."""
    import pandas as pd
    from app.routes.api import _attach_reference
    from app.services import data_loader as dl2
    import numpy as np

    class R:
        pass
    res = R()
    res.table = pd.DataFrame({"Timestamp": pd.date_range("2026-05-25", periods=4, freq="15min"), "Value": [70.0, 71, 72, 73]})
    res.keep = np.array([True, False, True, True, True])
    token = dl2._LAST_EXTRAS.set({"Outside Temperature [Fahrenheit]": [80.0, 99.0, 81.0, 82.0, 83.0]})
    try:
        _attach_reference(res, 5)
    finally:
        dl2._LAST_EXTRAS.reset(token)
    assert res.table.attrs["reference"]["values"] == [80.0, 81.0, 82.0, 83.0]


def test_ai_report_reads_the_outside_temperature():
    """Built-in wording (no API key) and the AI prompt both cover the outside temperature."""
    import numpy as np
    import pandas as pd
    from app.services import report_ai
    from app.services.results_facts import compute_facts
    ts = pd.date_range("2026-05-25 06:00", periods=96 * 3, freq="15min")
    raw = pd.DataFrame({"Timestamp": ts, "Value": 74 + 3 * np.sin(np.arange(len(ts)) / 15),
                        "Site": "La-Z-Boy Jensen Beach", "Outside Temperature [Fahrenheit]": 82.0 + (np.arange(len(ts)) % 9),
                        "ExtremeFlag": np.arange(len(ts)) % 7 == 0, "Day/Night": "Day"})
    f = compute_facts(raw, location="Test", units="°F")
    o = f["outside_temperature"]
    assert o["relationship"] and o["gap_mean"] > 0 and o["extreme_pct_all"] is not None
    t = report_ai.write_report_text(f, "")
    assert t.source == "built-in" and any("Outside minus measured value" in b for b in t.content["outside_temperature"])
    assert "outside_temperature" in report_ai.KEYS and "FACTS.outside_temperature" in report_ai.SYSTEM_PROMPT
    f2 = dict(f, outside_temperature=None)
    assert report_ai.write_report_text(f2, "").content["outside_temperature"] == []
