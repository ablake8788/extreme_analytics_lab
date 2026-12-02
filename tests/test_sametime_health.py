"""Same weekday & time baseline (engine + due diligence) and equipment health measures."""
import numpy as np
import pandas as pd
import pytest

from app.services.extreme_change_engine import ChangeParams, ExtremeParams, MaterialityWeights, run_analysis, same_time_parts


def _schedule(days=70, step_min=15, seed=0, recovery_growth=0.0):
    """Building-like temperature: 64 at night, 72 when occupied (07:00-18:00), a ramp each
    morning whose length can grow day by day (recovery_growth minutes per day)."""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2025-01-06", periods=days * 1440 // step_min, freq=f"{step_min}min")
    v = np.empty(len(ts))
    for i, t in enumerate(ts):
        day = (t - ts[0]).days
        ramp = 60 + recovery_growth * day               # minutes
        m = t.hour * 60 + t.minute
        start = 7 * 60
        if m < start or m >= 18 * 60:
            v[i] = 64.0
        elif m < start + ramp:
            v[i] = 64.0 + 8.0 * (m - start) / ramp
        else:
            v[i] = 72.0
    return ts, v + rng.normal(0, 0.15, len(ts))


def test_sametime_ignores_the_regular_schedule():
    ts, v = _schedule()
    ch, w = ChangeParams(), MaterialityWeights()
    boll = run_analysis(ts, v, ExtremeParams(baseline_method="bollinger"), ch, w).table
    same = run_analysis(ts, v, ExtremeParams(baseline_method="sametime"), ch, w).table
    hr = pd.to_datetime(boll.Timestamp).dt.hour
    trans = hr.isin([7, 8, 18])
    b_tr = boll.ExtremeFlag.astype(bool)[trans].mean()
    s_tr = same.ExtremeFlag.astype(bool)[trans].mean()
    assert b_tr > 0.15            # rolling baseline flags the start-up / setback
    assert s_tr < 0.06            # same-time baseline does not
    assert same.ZScore.iloc[: 14 * 96].isna().mean() > 0.9   # first two weeks: not enough history


def test_sametime_flags_a_real_fault():
    ts, v = _schedule()
    v = v.copy()
    fault = (ts >= "2025-03-05 10:00") & (ts < "2025-03-05 14:00")
    v[fault] += 5.0                                   # 5 degrees too warm at midday, one day
    t = run_analysis(ts, v, ExtremeParams(baseline_method="sametime"), ChangeParams(), MaterialityWeights()).table
    assert t.ExtremeFlag.astype(bool)[fault].mean() > 0.9


def test_sametime_needs_a_time_column():
    with pytest.raises(ValueError):
        same_time_parts(list(range(100)), np.arange(100.0))


def test_due_diligence_recalculates_sametime_exactly():
    from app.services.due_diligence import build_due_diligence
    ts, v = _schedule(days=40, step_min=30)
    v[500:503] = np.nan                               # missing values must not break either side
    e = ExtremeParams(baseline_method="sametime")
    r = run_analysis(ts, v, e, ChangeParams(), MaterialityWeights())
    _, s = build_due_diligence(ts, v, r, e, ChangeParams(), MaterialityWeights(), units="F")
    assert s["calculations_ok"] and s["differences"] == 0


def test_mann_kendall_and_theil_sen():
    from app.services.equipment_health import mann_kendall, theil_sen
    s, p = mann_kendall([1, 2, 3, 4, 5, 6, 7, 8])
    assert s == 28 and p < 0.01
    _, p2 = mann_kendall([3, 1, 4, 1, 5, 9, 2, 6])
    assert p2 > 0.05
    b, a = theil_sen([0, 1, 2, 3, 4], [1, 3, 5, 7, 100])   # one outlier does not move the slope
    assert b == pytest.approx(2.0)


def test_cycle_turns_ignore_noise():
    from app.services.equipment_health import cycle_turns
    x = np.r_[np.linspace(0, 5, 20), np.linspace(5, 0, 20), np.linspace(0, 5, 20)]
    x = x + np.random.default_rng(2).normal(0, 0.05, len(x))
    assert cycle_turns(x, 1.0).sum() == 2             # one peak, one trough; the noise is not counted


def test_health_finds_slower_recovery():
    from app.services.trend_insights import compute_insights
    ts, v = _schedule(days=240, step_min=30, recovery_growth=0.5)   # ramp 60 -> 180 min
    df = pd.DataFrame({"Timestamp": ts, "Value": v, "ExtremeFlag": False, "State": "Normal"})
    ins = compute_insights(df, "F")
    h = ins["health"]
    assert h["recovery"]["available"] and h["recovery"]["heating_days"] > 150
    t = {x["key"]: x for x in h["trend_tests"]}
    assert t["recovery_min"]["direction"] == "rising" and t["recovery_min"]["worsening"]
    assert t["recovery_rate"]["direction"] == "falling"
    assert any(s["title"] == "Trend: morning recovery time" and "lost capacity" in s["text"] for s in ins["signals"])
    rows = [r for r in ins["monthly"] if r.get("recovery_min") is not None]
    assert rows[-1]["recovery_min"] > rows[0]["recovery_min"]


def test_evaluation_scores_follow_the_baseline():
    from app.services.app_evaluation import build_evaluation
    ts, v = _schedule(days=60, step_min=30)
    ch, w = ChangeParams(), MaterialityWeights()
    out = {}
    for m in ("bollinger", "sametime"):
        e = ExtremeParams(baseline_method=m)
        r = run_analysis(ts, v, e, ch, w)
        _, s = build_evaluation(ts, v, r, e, ch, w, units="F")
        out[m] = s["scores"]
    assert out["sametime"]["Anomaly detection on this data"] >= out["bollinger"]["Anomaly detection on this data"]
    assert out["sametime"]["Context awareness"] == 7 and out["bollinger"]["Context awareness"] == 6
    assert out["sametime"]["Anomaly detection on this data"] <= 9


class _Resp:
    def __init__(self, code, body, headers=None):
        self.status_code, self._body, self.headers = code, body, headers or {}

    def json(self):
        return self._body


def test_openai_429_says_which_problem(monkeypatch):
    from app.services import report_ai
    msg, retry = report_ai.openai_429_reason(_Resp(429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}))
    assert "no credit" in msg and not retry
    msg, retry = report_ai.openai_429_reason(_Resp(429, {"error": {"code": "rate_limit_exceeded", "message": "Rate limit reached"}}))
    assert "too many requests" in msg and retry
    calls = []

    def fake_post(*a, **k):
        calls.append(1)
        return _Resp(429, {"error": {"code": "rate_limit_exceeded"}}, {"retry-after": "0"}) if len(calls) == 1 else _Resp(200, {})
    monkeypatch.setattr(report_ai.requests, "post", fake_post)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert report_ai.post_openai({}, "k", 5).status_code == 200 and len(calls) == 2   # retried once
    calls.clear()
    monkeypatch.setattr(report_ai.requests, "post", lambda *a, **k: calls.append(1) or _Resp(429, {"error": {"code": "insufficient_quota"}}))
    assert report_ai.post_openai({}, "k", 5).status_code == 429 and len(calls) == 1   # no point retrying
