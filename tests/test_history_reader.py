"""History tab: saved runs are listed and their report & chart are rebuilt from the saved results
(SQL Server is replaced by a stand-in that answers each query with rows like the real tables)."""
import json
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from app.routes.api import params_from
from app.services import history_reader as hr
from app.services.extreme_change_engine import run_analysis
from app.services.history_writer import RESULT_COLUMNS


def _saved_run():
    """One analysis, as history_writer saves it (ta.AnalysisResult rows + the run's JSON)."""
    rng = np.random.default_rng(3)
    ts = pd.date_range("2025-01-20", "2025-03-10", freq="30min")
    vals = 70 + 2 * np.sin(np.arange(len(ts)) / 48 * 2 * np.pi) + rng.normal(0, .4, len(ts))
    vals[1500:1530] += 9                                        # an excursion in February
    payload = {"value_column": "Sales floor temp [°F]", "window": 48, "k_e": 3, "max_gap_minutes": 0}
    ext, chg, w = params_from(payload)
    res = run_analysis(list(ts), list(vals), ext, chg, w)
    t = res.table.loc[:, ~res.table.columns.duplicated(keep="last")].copy()
    t["Day/Night"] = None
    for c in RESULT_COLUMNS:
        if c not in t.columns:
            t[c] = None
    rows = []
    for n, rec in enumerate(t[RESULT_COLUMNS].to_dict("records"), start=1):
        d = {("ReadingTime" if k == "Timestamp" else "DayNight" if k == "Day/Night" else k): v for k, v in rec.items()}
        d["Timestamp"], d["Day/Night"], d["RowNumber"] = rec["Timestamp"].to_pydatetime(), None, n
        rows.append(d)
    return rows, payload, res


class FakeDb:
    def __init__(self):
        self.rows, self.payload, self.res = _saved_run()
        self.sql = []

    def query(self, sql, *p):
        self.sql.append(sql)
        if "SELECT DISTINCT si.SiteName" in sql:
            return [{"SiteName": "La-Z-Boy Pickerington", "ChannelName": "Sales floor temp"},
                    {"SiteName": "Dayton NJ", "ChannelName": "Wh"}]
        if sql.startswith("SELECT TOP ("):
            run = {"AnalysisRunId": 7, "RunAtUtc": datetime(2026, 11, 28, 16, 40), "RunBy": "ablake", "Status": "ResultsLoaded",
                   "AppBuild": 34, "SiteName": "La-Z-Boy Pickerington", "ChannelName": "Sales floor temp", "UnitSymbol": "°F",
                   "FileName": "AHU1.xlsx", "ValueColumn": self.payload["value_column"], "BaselineMethod": "bollinger",
                   "Readings": len(self.rows), "FirstReading": self.rows[0]["Timestamp"], "LastReading": self.rows[-1]["Timestamp"],
                   "Extreme": sum(bool(r["ExtremeFlag"]) for r in self.rows), "Reports": 0}
            a, b, site = p[1], p[3], p[5]
            ok = (a is None or run["RunAtUtc"] >= a) and (b is None or run["RunAtUtc"] < b) and site in (None, run["SiteName"])
            return [run] if ok else []
        if "GROUP BY YEAR(ReadingTime)" in sql:
            df = pd.DataFrame(self.rows)
            g = df.groupby([df.Timestamp.dt.year, df.Timestamp.dt.month])
            return [{"Y": y, "M": m, "Readings": len(x), "FirstReading": x.Timestamp.min().to_pydatetime(),
                     "LastReading": x.Timestamp.max().to_pydatetime(), "Extreme": int(x.ExtremeFlag.sum())} for (y, m), x in g]
        if "WHERE ar.AnalysisRunId = ?" in sql:
            if p[0] != 7:
                return []
            return [{"AnalysisRunId": 7, "RunAtUtc": datetime(2026, 11, 28, 16, 40), "RunBy": "ablake", "Status": "ResultsLoaded",
                     "ValueColumn": self.payload["value_column"], "ParametersJson": json.dumps(self.payload),
                     "SummaryJson": json.dumps(self.res.summary, default=str), "MaxGapMinutes": 0, "AppBuild": 34,
                     "SiteName": "La-Z-Boy Pickerington", "ChannelName": "Sales floor temp", "UnitSymbol": "°F",
                     "FileName": "AHU1.xlsx"}]
        if "FROM ta.AnalysisResult AS a WHERE" in sql:
            a, b = p[2], p[4]
            return [{c: r[c] for c in RESULT_COLUMNS} for r in self.rows
                    if (a is None or r["Timestamp"] >= a) and (b is None or r["Timestamp"] < b)]
        if "FROM ta.TimeGap" in sql:
            return [{"N": 0}]
        raise AssertionError("unexpected query: " + sql[:80])


@pytest.fixture
def db(monkeypatch):
    f = FakeDb()
    monkeypatch.setattr(hr, "_query", f.query)
    return f


def test_period_choices():
    t = date(2026, 11, 28)
    assert hr.period_range("today", today=t) == (t, t)
    assert hr.period_range("7d", today=t) == (date(2026, 11, 22), t)
    assert hr.period_range("month", today=t) == (date(2026, 11, 1), t)
    assert hr.period_range("lastmonth", today=t) == (date(2026, 10, 1), date(2026, 10, 31))
    assert hr.period_range("year", today=t) == (date(2026, 1, 1), t)
    assert hr.period_range("all", today=t) == (None, None)
    assert hr.period_range("custom", "2026-11-20", "2026-11-01") == (date(2026, 11, 1), date(2026, 11, 20))
    with pytest.raises(hr.HistoryReadError):
        hr.period_range("custom", "11/20/2026", None)


def test_runs_periods_and_filters(db):
    assert hr.filters()["sites"] == ["Dayton NJ", "La-Z-Boy Pickerington"]
    runs = hr.list_runs(date(2026, 11, 1), date(2026, 11, 30), "La-Z-Boy Pickerington")
    assert [r["AnalysisRunId"] for r in runs] == [7] and runs[0]["Readings"] == len(db.rows) and runs[0]["RunAt"]
    assert hr.list_runs(date(2026, 10, 1), date(2026, 10, 31)) == []
    p = hr.run_periods(7)
    assert [m["label"] for m in p["months"]] == ["January 2025", "February 2025", "March 2025"]
    assert p["months"][1]["start"] == "2025-02-01" and p["months"][1]["end"] == "2025-03-01"
    assert sum(m["readings"] for m in p["months"]) == len(db.rows)


def test_rebuilt_report_matches_the_original(db):
    from app.services.report_generator import generate_findings
    rep = hr.build_report(7)
    t = rep["table"]
    assert len(t) == len(db.res.table) and list(t.columns) == RESULT_COLUMNS
    for k in ("row_count", "extreme_periods", "persistent_periods", "confirmed_shift_periods",
              "abnormal_change_periods", "material_change_periods", "material_extreme_periods"):
        assert rep["summary"][k] == db.res.summary[k], k
    assert abs(rep["summary"]["max_abs_zscore"] - db.res.summary["max_abs_zscore"]) < 1e-9
    assert generate_findings(t, rep["summary"], rep["ext_params"], rep["chg_params"]) == \
        generate_findings(db.res.table, db.res.summary, rep["ext_params"], rep["chg_params"])
    assert rep["chart_png"][:4] == b"\x89PNG" and "history run #7" in rep["markdown"]
    assert rep["base_name"].endswith("_report_20250120-20250310")


def test_one_month_and_errors(db):
    rep = hr.build_report(7, date(2025, 2, 1), date(2025, 3, 1))
    ts = rep["table"]["Timestamp"]
    assert ts.min() >= pd.Timestamp("2025-02-01") and ts.max() < pd.Timestamp("2025-03-01")
    assert rep["summary"]["row_count"] == len(rep["table"]) and rep["period"] == "20250201-20250228"
    with pytest.raises(hr.HistoryReadError, match="No saved readings"):
        hr.build_report(7, date(2024, 1, 1), date(2024, 2, 1))
    with pytest.raises(hr.HistoryReadError, match="not in the history"):
        hr.build_report(99)


def test_routes(db, monkeypatch):
    from app import create_app
    c = create_app().test_client()
    assert c.get("/api/history/filters").get_json()["sites"]
    r = c.get("/api/history/runs?period=all").get_json()
    assert r["runs"][0]["AnalysisRunId"] == 7 and r["from"] is None
    assert c.get("/api/history/runs?period=custom&from=bad").status_code == 400
    assert len(c.get("/api/history/runs/7/periods").get_json()["months"]) == 3
    d = c.post("/api/history/runs/7/report", json={"start": "2025-02-01", "end": "2025-03-01"}).get_json()
    assert d["chart_png_base64"] and d["markdown"].startswith("# Results Analysis")
    assert [x["kind"] for x in d["reports"]] == ["docx", "xlsx"] and d["run"]["site"] == "La-Z-Boy Pickerington"
    f = c.get(f"/api/ai-report/file/{d['reports'][0]['token']}")
    assert f.status_code == 200 and f.data[:2] == b"PK"
    assert c.post("/api/history/runs/99/report", json={}).status_code == 400


def test_switched_off_gives_a_clear_message(monkeypatch):
    from app import create_app
    from app.services.history_db import HistorySettings
    monkeypatch.setattr(hr, "_settings", lambda: HistorySettings(enabled=False))
    r = create_app().test_client().get("/api/history/filters")
    assert r.status_code == 400 and "switched off" in r.get_json()["error"]
