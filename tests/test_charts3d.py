"""3D report charts: every chart renders in 3D and 2D, the switch works, and a
failing 3D chart falls back to the 2D one."""
import datetime as dt
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd
import pytest

from app.services import charts3d
from app.services import report_docx as rd
from app.services import report_generator as rg
from app.services import report_xlsx as rx
from app.services import report_xlsx_charts as rc
from app.services.extreme_change_engine import ChangeParams, ExtremeParams, MaterialityWeights, run_analysis
from app.services.results_facts import compute_facts, prepare

PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="module")
def data():
    t = pd.date_range("2025-07-20", periods=24 * 96, freq="15min")       # crosses a month end
    h = t.hour + t.minute / 60
    v = np.where((h >= 10) & (h < 19), 74.9, 80.0) + np.random.default_rng(3).normal(0, 0.3, len(t))
    s = pd.Series(v, index=t)
    s[(t >= "2025-07-27 22:00") & (t < "2025-07-28 07:00")] = 72.6
    s = s[~((t >= "2025-08-02 10:00") & (t < "2025-08-02 22:00"))]
    r = run_analysis(list(s.index), list(s.values), ExtremeParams(window=20, max_gap_minutes=0), ChangeParams(), MaterialityWeights())
    tb = r.table.copy()
    tb["Day/Night"] = np.where((tb.Timestamp.dt.hour >= 7) & (tb.Timestamp.dt.hour < 19), "Day", "Night")
    raw = pd.read_csv(io.StringIO(tb.to_csv(index=False)))
    f = compute_facts(raw, "Test Building, AHU 1", "°F", "test.csv")
    d = rx.normalize(raw)
    ivl = float(d.Timestamp.diff().dt.total_seconds().median() / 60); rx.IVL[0] = ivl
    ev = rx.find_events(d, ivl); gaps = rx.find_gaps(d, ivl); mt = rx.monthly_table(d, ev, gaps, ivl)
    mt["label"] = [dt.date(m // 100, m % 100, 1).strftime("%b %Y") for m in mt.index]
    return dict(r=r, f=f, prep=prepare(raw), d=d, gaps=gaps, mt=mt)


def _all_charts(x):
    return {
        "analysis": lambda: rg.render_chart_png(x["r"].table, "Value", ExtremeParams(window=20)),
        "daily_cycle": lambda: rd._chart_daily(x["f"], "°F"),
        "overview": lambda: rd._chart_overview(x["prep"], x["f"], "°F"),
        "monthly": lambda: rc.monthly_panels(x["mt"], unit="°F"),
        "events": lambda: rc.events_and_directions(x["mt"]),
        "heatmap": lambda: rc.hour_heatmap(x["d"]),
        "daily": lambda: rc.daily_overview(x["d"], x["gaps"], unit="°F"),
        "month": lambda: rc.month_detail(x["d"][x["d"].Timestamp.dt.month == 8], x["gaps"], title="Aug 2025", unit="°F"),
    }


def test_style_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_CONFIG", str(tmp_path / "none.ini"))
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(tmp_path / "none_local.ini"))
    monkeypatch.delenv("APP_CHART_STYLE", raising=False)
    assert charts3d.chart_style() == "3d"                      # default
    ini = tmp_path / "c.ini"; ini.write_text("[reports]\nchart_style = 2d ; flat\n")
    monkeypatch.setenv("APP_CONFIG", str(ini))
    assert charts3d.chart_style() == "2d"
    local = tmp_path / "l.ini"; local.write_text("[reports]\nchart_style = 3d\n")
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(local))         # config.local.ini overrides config.ini
    assert charts3d.chart_style() == "3d"
    local.write_text("[reports]\nchart_style = 2d\n")
    monkeypatch.setenv("APP_CHART_STYLE", "3D")                # environment wins
    assert charts3d.enabled()


@pytest.mark.parametrize("style", ["3d", "2d"])
def test_every_report_chart_renders(monkeypatch, data, style):
    monkeypatch.setenv("APP_CHART_STYLE", style)
    calls = []
    real_run = charts3d.run
    monkeypatch.setattr(charts3d, "run", lambda name, fn, *a, **k: calls.append(name) or real_run(name, fn, *a, **k))
    for name, make in _all_charts(data).items():
        png = make()
        assert png[:8] == PNG and len(png) > 5000, name
    assert len(calls) == (8 if style == "3d" else 0)


def test_3d_chart_is_not_the_2d_chart(monkeypatch, data):
    monkeypatch.setenv("APP_CHART_STYLE", "3d")
    a = rc.monthly_panels(data["mt"], unit="°F")
    monkeypatch.setenv("APP_CHART_STYLE", "2d")
    b = rc.monthly_panels(data["mt"], unit="°F")
    assert a != b


def test_failing_3d_chart_falls_back_to_2d(monkeypatch, data):
    monkeypatch.setenv("APP_CHART_STYLE", "3d")
    def boom(*a, **k):
        raise RuntimeError("no 3d today")
    monkeypatch.setattr(charts3d, "analysis_chart", boom)
    png = rg.render_chart_png(data["r"].table, "Value", ExtremeParams(window=20))
    assert png[:8] == PNG
