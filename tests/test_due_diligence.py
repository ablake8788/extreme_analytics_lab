"""Due diligence report: independent recalculation matches the engine for every
method, data checks find zero runs / flat readings / gaps, and the API builds
the Word file."""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd
import pytest

from app.services.due_diligence import build_due_diligence, recalculate, calculation_checks
from app.services.extreme_change_engine import ChangeParams, ExtremeParams, MaterialityWeights, run_analysis


def _series(n=3000, zeros=(1000, 1030), flat=(2000, 2030), gap=(2500, 2540)):
    rng = np.random.default_rng(5)
    t = pd.date_range("2025-07-01", periods=n, freq="15min")
    v = 70 + np.sin(np.arange(n) / 30) * 3 + rng.normal(0, 0.3, n)
    v[zeros[0]:zeros[1]] = 0
    v[flat[0]:flat[1]] = 71.25
    keep = np.ones(n, bool); keep[gap[0]:gap[1]] = False
    return list(t[keep]), list(v[keep])


@pytest.mark.parametrize("method", ["bollinger", "ewma", "mad", "percentile", "iqr"])
@pytest.mark.parametrize("n_exit", [1, 2])
@pytest.mark.parametrize("max_gap", [0, 30])
def test_recalculation_matches_engine(method, n_exit, max_gap):
    t, v = _series()
    ext = ExtremeParams(baseline_method=method, window=20, n_exit=n_exit, max_gap_minutes=max_gap)
    chg, w = ChangeParams(), MaterialityWeights()
    r = run_analysis(t, v, ext, chg, w)
    mine = recalculate(v, r.gap_minutes, ext, chg, w)
    checks = calculation_checks(r.table, mine, r.summary, ext)
    assert all(c.ok for c in checks), [(c.name, c.note) for c in checks if not c.ok]


def test_detects_a_wrong_result():
    t, v = _series()
    ext, chg, w = ExtremeParams(window=20), ChangeParams(), MaterialityWeights()
    r = run_analysis(t, v, ext, chg, w)
    r.table.loc[100, "UpperLimit"] += 1.0          # tamper with one value
    _, sm = build_due_diligence(t, v, r, ext, chg, w)
    assert not sm["calculations_ok"] and sm["differences"] == 1


def test_data_findings_and_document():
    t, v = _series()
    ext, chg, w = ExtremeParams(window=20), ChangeParams(), MaterialityWeights()
    r = run_analysis(t, v, ext, chg, w)
    blob, sm = build_due_diligence(t, v, r, ext, chg, w, location="AHU 1", units="°F", source_name="x.csv")
    titles = " | ".join(f["title"] for f in sm["findings_list"])
    assert sm["calculations_ok"]
    assert "zero readings" in titles and "Flat" in titles and "time gap" in titles
    from docx import Document
    text = "\n".join(p.text for p in Document(io.BytesIO(blob)).paragraphs)
    assert "Due Diligence Report" in text and "Final conclusion" in text and "The calculations are correct." in text


def test_clean_daily_data_has_no_outage_findings():
    t = pd.date_range("2024-01-01", periods=400, freq="D")
    v = 1000 + np.random.default_rng(1).normal(0, 30, 400)
    ext, chg, w = ExtremeParams(window=20), ChangeParams(), MaterialityWeights()
    r = run_analysis(list(t), list(v), ext, chg, w)
    _, sm = build_due_diligence(list(t), list(v), r, ext, chg, w)
    titles = [f["title"] for f in sm["findings_list"]]
    assert sm["calculations_ok"] and not any("zero" in x for x in titles)
    assert any("daily data" in x for x in titles)        # method fit is still reported


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_MODE", "local")
    from app import create_app
    from app.config import Config
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path)
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_api_builds_the_word_file(client):
    t, v = _series(n=800, zeros=(300, 320), flat=(500, 530), gap=(600, 610))
    csv = pd.DataFrame({"Timestamp": t, "Temp": v}).to_csv(index=False).encode()
    up = client.post("/api/upload", data={"file": (io.BytesIO(csv), "AHU1 temps.csv")}, content_type="multipart/form-data")
    assert up.status_code == 200, up.get_data(as_text=True)
    token = up.get_json()["token"]
    r = client.post("/api/due-diligence", json={"token": token, "value_column": "Temp", "timestamp_column": "Timestamp",
                                                "location": "AHU 1", "units": "°F", "file_base": "AHU1 temps.csv"})
    assert r.status_code == 200, r.get_data(as_text=True)
    d = r.get_json()
    rep = d["reports"][0]
    assert rep["filename"].startswith("AHU1_temps_due_diligence_") and rep["filename"].endswith(".docx")
    assert d["summary"]["calculations_ok"] and d["summary"]["findings_list"]
    f = client.get(f"/api/ai-report/file/{rep['token']}")
    assert f.status_code == 200 and f.data[:2] == b"PK"


def test_api_needs_an_upload(client):
    r = client.post("/api/due-diligence", json={"token": "nope"})
    assert r.status_code == 400


@pytest.mark.parametrize("method", ["bollinger", "ewma"])
@pytest.mark.parametrize("scale", [1, 1e5])
def test_flat_readings_do_not_cause_false_differences(method, scale):
    """Stuck readings make the window spread zero apart from rounding noise; the
    check must not report that noise as a calculation difference."""
    rng = np.random.default_rng(3)
    v = (70 + np.cumsum(rng.normal(0, .5, 4000))) * scale
    v[1000:1100] = 71.37 * scale; v[2000:2050] = 68.913 * scale; v[3000:3200] = v[2999]
    t = pd.date_range("2025-01-01", periods=4000, freq="15min")
    ext, chg, w = ExtremeParams(window=20, baseline_method=method), ChangeParams(), MaterialityWeights()
    r = run_analysis(list(t), list(v), ext, chg, w)
    _, sm = build_due_diligence(list(t), list(v), r, ext, chg, w)
    assert sm["calculations_ok"], sm
    titles = [f["title"] for f in sm["findings_list"]]
    assert any("Flat" in x for x in titles)
