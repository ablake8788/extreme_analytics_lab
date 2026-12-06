"""Speed-ups must not change any result: caches, fast records, fast Excel rows."""
import io
import time

import numpy as np
import openpyxl
import pandas as pd

from app.services.extreme_change_engine import (ChangeParams, ExtremeParams, MaterialityWeights,
                                                clear_result_cache, run_analysis)


def _series(n=3000, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    v = 70 + 3 * np.sin(np.arange(n) / 30) + rng.normal(0, 0.4, n)
    v[500:510] += 6
    return ts, v


def test_result_cache_returns_equal_independent_copies():
    clear_result_cache()
    ts, v = _series()
    a = run_analysis(ts, v, ExtremeParams(), ChangeParams(), MaterialityWeights())
    b = run_analysis(ts, v, ExtremeParams(), ChangeParams(), MaterialityWeights())
    pd.testing.assert_frame_equal(a.table, b.table)
    assert a.summary == b.summary and "Timestamp" in b.table.columns
    b.table.loc[0, "Value"] = -999                         # changing one copy does not touch the cache
    c = run_analysis(ts, v, ExtremeParams(), ChangeParams(), MaterialityWeights())
    assert c.table.loc[0, "Value"] != -999
    d = run_analysis(ts, v, ExtremeParams(k_e=2.5), ChangeParams(), MaterialityWeights())   # other settings: new result
    assert d.summary["extreme_periods"] != a.summary["extreme_periods"] or not d.table.equals(a.table)


def test_read_cache_sees_a_changed_file(tmp_path):
    from app.services.data_loader import read_table
    p = tmp_path / "x.csv"
    p.write_text("Timestamp,Value\n2025-01-01 00:00,1\n2025-01-01 00:15,2\n")
    a = read_table(str(p))
    a.iloc[0, 1] = 99                                       # caller's copy only
    assert read_table(str(p)).iloc[0, 1] == 1
    time.sleep(0.01)
    p.write_text("Timestamp,Value\n2025-01-01 00:00,5\n2025-01-01 00:15,6\n2025-01-01 00:30,7\n")
    b = read_table(str(p))
    assert len(b) == 3 and b.iloc[0, 1] == 5


def test_fast_records_match_the_old_conversion():
    import math
    from app.routes.api import _clean_record, _fast_records
    ts, v = _series(800)
    t = run_analysis(ts, v, ExtremeParams(), ChangeParams(), MaterialityWeights()).table
    old_t = t.copy()
    for col in ("Timestamp", "EventStartTime", "EventEndTime"):
        if col in old_t.columns:
            old_t[col] = old_t[col].apply(lambda x: None if x is None or str(x) in ("NaT", "None") or pd.isna(x) else str(x))
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        old = [_clean_record(r) for r in old_t.to_dict(orient="records")]
    assert old == _fast_records(t)


def test_fast_excel_rows_are_identical_to_openpyxl():
    from app.services.stat_report_files import build_xlsx
    ts, v = _series(1500)
    t = run_analysis(ts, v, ExtremeParams(), ChangeParams(), MaterialityWeights()).table
    t["Note"] = ["a & <b>" if i % 7 == 0 else None for i in range(len(t))]     # text that needs escaping
    data = build_xlsx("# Title\n", None, t)
    ws = openpyxl.load_workbook(io.BytesIO(data))["Data"]
    rows = list(ws.iter_rows(values_only=True))
    assert len(rows) == len(t) + 1
    cols = list(rows[0])
    k = cols.index("Value")
    assert all(abs(rows[i + 1][k] - t["Value"].iloc[i]) < 1e-12 for i in range(0, len(t), 97))
    assert rows[1][cols.index("Note")] == "a & <b>" and rows[8][cols.index("Note")] == "a & <b>"
    import datetime
    assert isinstance(rows[5][cols.index("Timestamp")], datetime.datetime)
    assert ws.cell(row=600, column=cols.index("Timestamp") + 1).number_format == "yyyy-mm-dd hh:mm:ss"
    back = pd.read_excel(io.BytesIO(data), sheet_name="Data")
    assert back.shape == (len(t), len(cols))


def test_due_diligence_fast_rolling_equals_loop():
    from app.services.due_diligence import _roll, _std1
    rng = np.random.default_rng(3)
    a = rng.normal(10, 2, 5000)
    a[[7, 400, 401]] = np.nan
    for how, fn in (("std", _std1), ("mean", np.mean), ("mad", lambda x: float(np.median(np.abs(x - np.median(x)))))):
        np.testing.assert_array_equal(_roll(a, 20, fn, how), _roll(a, 20, fn))


def test_fast_excel_reader_matches_openpyxl(tmp_path):
    from app.services import data_loader
    p = tmp_path / "s.xlsx"
    df = pd.DataFrame({"Timestamp": pd.date_range("2025-01-01", periods=50, freq="h"),
                       "Value": np.linspace(1, 2, 50), "Note": ["x"] * 25 + [None] * 25})
    df.to_excel(p, index=False)
    a = data_loader.read_excel_fast(str(p))
    b = pd.read_excel(str(p), engine="openpyxl")
    pd.testing.assert_frame_equal(a, b)
    old = data_loader._ENGINE
    try:
        data_loader._ENGINE = "no-such-engine"        # a failing fast reader falls back to openpyxl
        pd.testing.assert_frame_equal(data_loader.read_excel_fast(str(p)), b)
    finally:
        data_loader._ENGINE = old
