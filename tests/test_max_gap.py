"""Max time gap: a reading that comes more than max_gap_minutes after the
previous reading is removed - not in any calculation, not in the results."""
import numpy as np
import pandas as pd

from app.services.extreme_change_engine import (ChangeParams, ExtremeParams, MaterialityWeights,
                                                run_analysis, time_gaps)


def _series(gap_minutes=120, spike=50.0, n=60):
    """15-min readings, one long gap; the first reading after the gap is a spike."""
    t = list(pd.date_range("2026-01-01", periods=n, freq="15min"))
    after = [t[-1] + pd.Timedelta(minutes=gap_minutes) + pd.Timedelta(minutes=15 * i) for i in range(10)]
    rng = np.random.default_rng(1)
    v = list(20 + rng.normal(0, 0.3, n)) + [spike] + list(20 + rng.normal(0, 0.3, 9))
    return t + after, v, n          # index n = first reading after the gap


def _run(t, v, max_gap):
    return run_analysis(t, v, ExtremeParams(max_gap_minutes=max_gap), ChangeParams(), MaterialityWeights())


def test_reading_after_long_gap_is_removed():
    t, v, i = _series()
    res = _run(t, v, 30)
    assert len(res.table) == len(t) - 1
    assert pd.Timestamp(t[i]) not in set(pd.to_datetime(res.table["Timestamp"]))
    assert 50.0 not in set(res.table["Value"])
    assert res.summary["skipped_readings"] == 1 and res.summary["readings_in_file"] == len(t)
    assert res.summary["row_count"] == len(t) - 1


def test_same_result_as_deleting_the_reading():
    t, v, i = _series()
    with_limit = _run(t, v, 30).table
    removed = _run(t[:i] + t[i + 1:], v[:i] + v[i + 1:], 0).table
    assert np.allclose(with_limit["MovingAverage"], removed["MovingAverage"], equal_nan=True)
    assert list(with_limit["State"]) == list(removed["State"])


def test_consecutive_long_gaps_are_all_removed():
    t = list(pd.date_range("2026-01-01 08:00", periods=40, freq="15min"))
    t += [t[-1] + pd.Timedelta(minutes=120), t[-1] + pd.Timedelta(minutes=165)]       # 120 and 45 min gaps
    t += [t[-1] + pd.Timedelta(minutes=15 * k) for k in (1, 2, 3)]                     # back to 15 min
    v = [20.0] * len(t)
    res = _run(t, v, 30)
    assert res.summary["skipped_readings"] == 2 and len(res.table) == len(t) - 2
    assert res.table["TimeGap_min"].iloc[40] == 15                                     # first reading used again


def test_switched_off_with_zero():
    t, v, i = _series()
    res = _run(t, v, 0)
    assert len(res.table) == len(t) and bool(res.table.iloc[i]["ExtremeFlag"]) is True
    assert res.summary["skipped_readings"] == 0


def test_gap_equal_to_limit_is_kept():
    t, v, i = _series(gap_minutes=30)
    assert len(_run(t, v, 30).table) == len(t)


def test_not_applied_to_daily_data():
    t = pd.date_range("2026-01-01", periods=20, freq="D")
    res = run_analysis(t, [100.0] * 19 + [200.0], ExtremeParams(window=10, max_gap_minutes=30),
                       ChangeParams(roc_baseline_window=10), MaterialityWeights())
    assert res.summary["skipped_readings"] == 0 and "not applied" in res.summary["max_gap_note"]
    assert bool(res.table.iloc[-1]["ExtremeFlag"]) is True


def test_no_time_column():
    gap, skip, note = time_gaps(pd.RangeIndex(5), 30)
    assert not skip.any() and "no time column" in note


def test_form_has_the_field_and_api_accepts_it():
    from app import create_app
    app = create_app()
    app.config["TESTING"] = True
    html = app.test_client().get("/").get_data(as_text=True)
    assert 'value="30"' in html.split('id="maxGapMinutes"')[1][:40]
    assert html.index('id="frequencyMinCount"') < html.index('id="maxGapMinutes"')
    from app.routes.api import _max_gap
    assert _max_gap("") == 0 and _max_gap("-5") == 0 and _max_gap("45") == 45


def test_daylight_saving_change_is_not_a_gap_when_utc_is_known():
    """8 Mar 2026: local clock jumps 02:00 -> 03:00, a normal 15-min step looks like 75 min."""
    utc = pd.date_range("2026-03-08 05:00", periods=40, freq="15min", tz="UTC")
    local = utc.tz_convert("America/New_York").tz_localize(None)
    v = [20.0] * len(utc)
    p = (ExtremeParams(max_gap_minutes=30), ChangeParams(), MaterialityWeights())
    assert run_analysis(list(local), v, *p).summary["skipped_readings"] == 1          # local time only: false gap
    r = run_analysis(list(local), v, *p, gap_times=list(utc))
    assert r.summary["skipped_readings"] == 0 and r.keep.all()


def _export_file(path):
    """Export layout with Timestamp (UTC) and Day/Night, 15-min readings, one 2-hour gap."""
    import openpyxl, datetime as dt
    utc = list(pd.date_range("2025-08-01 15:00", periods=60, freq="15min", tz="UTC"))
    utc = utc[:30] + [t + pd.Timedelta(minutes=105) for t in utc[30:]]                # gap before reading 30
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)"])
    ws.append(["MM/DD/YYYY", "hh:mm:ss", None, "seconds", None, "Fahrenheit"])
    for k, t in enumerate(utc):
        lt = t.tz_convert("America/New_York")
        ws.append([dt.datetime(lt.year, lt.month, lt.day), dt.time(lt.hour, lt.minute), "America/New_York",
                   int(t.timestamp()), "Day" if 7 <= lt.hour < 19 else "Night", 70.0 + (k % 5) * 0.3])
    wb.save(path)


def test_analyze_returns_gaps_before_and_after(tmp_path, monkeypatch):
    from app import create_app
    monkeypatch.setenv("APP_MODE", "local")
    f = tmp_path / "Jensen_Beach_AHU1.xlsx"
    _export_file(f)
    c = create_app().test_client()
    with open(f, "rb") as fh:
        up = c.post("/api/upload", data={"file": (fh, f.name)}).get_json()
    d = c.post("/api/analyze", json={"token": up["token"], "timestamp_column": "DateTime",
                                     "value_column": "AHU 1 (channel 0) [Fahrenheit]", "max_gap_minutes": "30"}).get_json()
    g = d["gaps"]
    assert g["measured_on"] == "UTC" and g["interval_minutes"] == 15 and len(g["items"]) == 1
    item = g["items"][0]
    assert item["Before source row"] == 32 and item["After source row"] == 33            # header + units row + data
    assert item["Gap minutes"] == 120 and item["Gap hours"] == 2 and item["Est. missing 15-min readings"] == 8
    assert g["columns"][:4] == ["Gap #", "Before timestamp", "Before value", "Before source row"]
    assert "Before: Day/Night" in g["columns"] and "After: Timestamp (UTC)" in g["columns"]
    assert d["removed_rows"][0]["State"] == "Removed (time gap)" and d["removed_rows"][0]["Day/Night"] in ("Day", "Night")
    assert len(d["rows"]) == 59 and all("Day/Night" in r for r in d["rows"])        # Day/Night kept for the listing
