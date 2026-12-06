"""Trends, next-day expected range, early warnings, signals and 'Ask about this analysis'."""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd
import pytest

from app.services.trend_insights import compute_insights
from app.services import ask_ai


def _hvac(days=430, seed=4):
    """15-min zone temperature: occupied 9-19 h at 70, night 64; from day 365 the
    daytime setpoint is 3 degrees higher and the loop oscillates more."""
    rng = np.random.default_rng(seed)
    t = pd.date_range("2025-01-01", periods=days * 96, freq="15min")
    h = t.hour + t.minute / 60
    base = np.where((h >= 9) & (h < 19), 70.0, 64.0)
    v = base + rng.normal(0, 0.15, len(t))
    late = np.arange(len(t)) >= 365 * 96
    v[late & (h >= 9) & (h < 19)] += 3
    v[late] += 0.6 * np.sign(np.sin(np.arange(late.sum()) * 1.7))          # more up/down swings
    v = np.round(v / 0.5) * 0.5                                              # sensor resolution 0.5
    s0 = min(100, days // 3) * 96
    v[s0:s0 + 40] = v[s0]                                                    # stuck 10 h
    v[-60:-50] += 6                                                          # recent excursion
    g0 = min(200, days // 2) * 96
    keep = np.ones(len(t), bool); keep[g0:g0 + 120] = False                  # 30 h gap
    return pd.DataFrame({"Timestamp": t[keep], "Value": v[keep], "ExtremeFlag": False, "State": "Normal"})


def test_insights_find_the_planted_signals():
    ins = compute_insights(_hvac(), "°F")
    assert ins["available"] and not ins["daily_data"]
    titles = " | ".join(s["title"] for s in ins["signals"])
    assert "Year-on-year change" in titles
    assert "More up/down swings than last year" in titles
    assert "Missing data" in titles
    assert "Early warning" in titles
    fc = ins["forecast"]
    assert fc["available"] and fc["typical_error"] < 1.5 and len(fc["next"]) >= 20
    m = {r["month"]: r for r in ins["monthly"]}
    assert m["Feb 2026"]["daytime"] - m["Feb 2025"]["daytime"] > 2.5


def test_daily_data_has_no_day_night_and_forecasts_a_week():
    t = pd.date_range("2024-01-01", periods=500, freq="D")
    v = 1000 + 100 * np.sin(np.arange(500) / 58) + np.random.default_rng(1).normal(0, 20, 500)
    ins = compute_insights(pd.DataFrame({"Timestamp": t, "Value": v}), "Wh")
    assert ins["daily_data"] and "daytime" not in ins["monthly"][0]
    assert ins["forecast"]["available"] and len(ins["forecast"]["next"]) == 7


def test_too_few_readings():
    ins = compute_insights(pd.DataFrame({"Timestamp": pd.date_range("2025-01-01", periods=10, freq="h"), "Value": range(10)}))
    assert not ins["available"]


def test_ask_without_key_gives_builtin_answer():
    facts = {"trends": compute_insights(_hvac(), "°F")}
    out = ask_ai.ask("Is the unit getting worse?", facts, api_key="")
    assert out["source"] == "built-in" and "Year-on-year" in out["answer"]


def test_ask_removes_invented_numbers(monkeypatch):
    class R:
        status_code = 200
        def json(self):
            return {"choices": [{"message": {"content": "Swings rose to 21.7 per day. The unit will fail in 37.5 days."}}]}
    monkeypatch.setattr(ask_ai.requests, "post", lambda *a, **k: R())
    out = ask_ai.ask("q", {"x": 21.7}, api_key="k", model="m")
    assert "21.7" in out["answer"] and "37.5" not in out["answer"] and out["removed"] == 1


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_MODE", "local")
    from app import create_app
    from app.config import Config
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path)
    import app.ai_settings as ais
    real = ais.load_ai_settings
    def no_key():
        s = real(); s.api_key = ""; return s
    monkeypatch.setattr(ais, "load_ai_settings", no_key)
    app = create_app(); app.config["TESTING"] = True
    return app.test_client()


def _upload(client):
    d = _hvac(days=60)
    csv = d[["Timestamp", "Value"]].rename(columns={"Value": "Temp"}).to_csv(index=False).encode()
    up = client.post("/api/upload", data={"file": (io.BytesIO(csv), "ahu.csv")}, content_type="multipart/form-data")
    assert up.status_code == 200
    return {"token": up.get_json()["token"], "value_column": "Temp", "timestamp_column": "Timestamp"}


def test_api_insights_and_ask(client):
    p = _upload(client)
    r = client.post("/api/insights", json={**p, "units": "°F"})
    assert r.status_code == 200, r.get_data(as_text=True)
    d = r.get_json()
    assert d["available"] and d["monthly"] and d["forecast"]["available"]
    a = client.post("/api/ask", json={**p, "question": "What should I check first?", "units": "°F"})
    assert a.status_code == 200 and a.get_json()["answer"]
    assert client.post("/api/ask", json={**p, "question": ""}).status_code == 400


def test_ai_reports_have_trends():
    from app.services.report_ai import write_report_text
    from app.services.report_docx import build_report
    from app.services.report_xlsx import build_xlsx_report
    from app.services.results_facts import compute_facts, prepare
    from app.services.extreme_change_engine import ExtremeParams, ChangeParams, MaterialityWeights, run_analysis
    from app.services.trend_insights import compact
    d = _hvac(days=60)
    r = run_analysis(list(d.Timestamp), list(d.Value), ExtremeParams(window=20), ChangeParams(), MaterialityWeights())
    raw = pd.read_csv(io.StringIO(r.table.to_csv(index=False)))
    f = compute_facts(raw, "AHU 1", "°F", "x.csv")
    f["trends"] = compact(compute_insights(raw, "°F"))
    text = write_report_text(f, "", "")
    assert "trends" in text.content
    from docx import Document
    doc = Document(io.BytesIO(build_report(prepare(raw), f, text, None)))
    assert any(p.text.startswith("5. Trends, forecast and early warnings") for p in doc.paragraphs)
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(build_xlsx_report(raw, f, text, "AHU 1", "°F", include_data=False)))
    assert "Trends" in wb.sheetnames


def test_evaluation_report_and_print_views(client):
    p = _upload(client)
    r = client.post("/api/evaluation", json={**p, "location": "AHU 1", "units": "°F", "file_base": "ahu.csv"})
    assert r.status_code == 200, r.get_data(as_text=True)
    d = r.get_json()
    rep = d["reports"][0]
    assert rep["filename"].startswith("ahu_evaluation_") and 1 <= d["summary"]["overall"] <= 10
    assert set(d["summary"]["scores"]) >= {"Calculation accuracy", "Forecasting", "Predictive maintenance"}
    pr = client.get(f"/api/ai-report/print/{rep['token']}")
    assert pr.status_code == 200 and b"Application Performance Evaluation" in pr.data and b"window.print" in pr.data and b"<img" in pr.data
    # Excel print view (statistical report files)
    f = client.post("/api/report/files", json={**p, "format": "xlsx", "file_base": "ahu.csv"})
    assert f.status_code == 200, f.get_data(as_text=True)
    tok = f.get_json()["reports"][0]["token"]
    px = client.get(f"/api/ai-report/print/{tok}")
    assert px.status_code == 200 and b"sheet-name" in px.data
    assert client.get("/api/ai-report/print/nope").status_code == 404


def test_insights_report_docx_with_questions():
    """Trends panel Word report: signals, monthly figures, forecast and the Q&A."""
    import io
    import numpy as np
    import pandas as pd
    from docx import Document
    from app.services.trend_insights import compute_insights
    from app.services.trends_report import build_trends_report
    ts = pd.date_range("2025-01-01", periods=24 * 4 * 120, freq="15min")
    v = 70 + 5 * np.sin(2 * np.pi * ts.hour / 24) + np.random.default_rng(1).normal(0, 0.5, len(ts))
    df = pd.DataFrame({"Timestamp": ts, "Value": v, "State": "Normal", "ExtremeFlag": False})
    ins = compute_insights(df, "F")
    blob = build_trends_report(ins, location="AHU1", units="F", source_name="x.xlsx",
                               qa=[{"question": "Is it getting worse?", "answer": "No.\n- Swings are stable", "source": "builtin"}])
    text = "\n".join(p.text for p in Document(io.BytesIO(blob)).paragraphs)
    assert "Trends, Forecast and Questions" in text
    assert "Questions and answers" in text and "Is it getting worse?" in text and "Swings are stable" in text
    blob2 = build_trends_report(ins, location="AHU1", units="F")
    assert "Questions and answers" not in "\n".join(p.text for p in Document(io.BytesIO(blob2)).paragraphs)
