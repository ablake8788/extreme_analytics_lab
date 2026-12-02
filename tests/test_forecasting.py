"""Tested adaptive forecast (forecasting.py) and the year-on-year health score."""
import numpy as np
import pandas as pd

from app.services.forecasting import adaptive_weights, combine, f_weekday, f_yesterday, forecast_v2, hourly_series
from app.services.trend_insights import _prepare, compute_insights


def _building(days=150, seed=0, step="15min"):
    """Daily schedule (64 night / 72 day) + slow 'weather' drift + noise."""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2025-01-06", periods=days * 96, freq=step)
    h = ts.hour + ts.minute / 60
    occ = ((h >= 7) & (h < 18)).astype(float)
    drift = np.cumsum(rng.normal(0, 0.02, len(ts)))            # weather-like wander
    drift -= pd.Series(drift).rolling(96 * 14, min_periods=1).mean().to_numpy()
    v = 64 + 8 * occ + drift + rng.normal(0, 0.3, len(ts))
    return pd.DataFrame({"Timestamp": ts, "Value": v, "ExtremeFlag": False, "State": "Normal"})


def test_methods_use_only_the_past():
    y = np.arange(24 * 40, dtype=float)
    assert np.isnan(f_yesterday(y, 1)[:24]).all() and f_yesterday(y, 1)[24] == 0
    assert f_yesterday(y, 3)[72] == 0                        # lead 3: the last full day before the origin
    wk = f_weekday(y, 1)
    assert np.isnan(wk[: 168 * 2]).all() and np.isfinite(wk[168 * 2])   # needs 2 of the 4 weeks


def test_adaptive_weights_favour_the_accurate_method():
    rng = np.random.default_rng(1)
    y = rng.normal(0, 1, 24 * 30)
    good = y + rng.normal(0, 0.1, len(y))
    bad = y + rng.normal(0, 1.0, len(y))
    w = adaptive_weights(y, {"good": good, "bad": bad}, k=7)
    assert np.nanmean(w[10:, 0]) > 0.9                       # 1 / error^2 weighting
    out = combine([good, bad], w)
    assert np.nanmean(np.abs(out[24 * 10:] - y[24 * 10:])) < np.nanmean(np.abs(bad[24 * 10:] - y[24 * 10:]))


def test_forecast_is_tested_and_honest():
    d = _prepare(_building())
    fc = forecast_v2(d, 15.0, "F")
    assert fc and fc["engine"] == "tested" and fc["method"] == "adaptive blend"
    bt = fc["backtest"]
    assert bt["test_days"] == 28 and 85 <= bt["coverage_pct"] <= 100
    assert fc["typical_error"] <= 1.05 * bt["naive_error"]   # never meaningfully worse than "yesterday"
    assert len(fc["horizon"]) == 7 and len(fc["week"]) == 7 and len(fc["next"]) == 24
    assert all(n["low"] < n["expected"] < n["high"] for n in fc["next"])
    assert abs(sum(fc["weights_now"].values()) - 1) < 0.02


def test_short_history_falls_back_to_the_simple_forecast():
    ins = compute_insights(_building(days=30), "F")
    assert ins["forecast"]["available"] and ins["forecast"].get("engine") != "tested"
    ins2 = compute_insights(_building(days=150), "F")
    assert ins2["forecast"]["engine"] == "tested" and "warnings" in ins2["forecast"]


def test_health_score_compares_with_the_same_month_a_year_earlier():
    from app.services.equipment_health import health_score
    rows = []
    for k, m in enumerate(pd.period_range("2025-01", "2026-06", freq="M")):
        worse = 1.0 + (0.8 if m.year == 2026 else 0.0)        # 2026: recovery 80% longer than a year before
        rows.append({"month": m.strftime("%b %Y"), "key": str(m), "full": True,
                     "recovery_min": 40 * worse, "recovery_rate": 4 / worse, "cycles_per_day": 3.0,
                     "not_recovered_pct": 5.0, "same_time_flag_pct": 4.0})
    hs = health_score(rows)
    assert hs["available"] and len(hs["monthly"]) == 6        # only months with a year-earlier month
    assert hs["average_last_3"] < 60 and hs["status"] == "Service recommended"
    assert hs["main_cause"] == "morning recovery time"
    rows_ok = [dict(r, recovery_min=40, recovery_rate=4) for r in rows]
    assert health_score(rows_ok)["average_last_3"] == 100
