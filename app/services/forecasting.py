"""
forecasting.py - day-ahead and 7-day forecasts for readings taken during the day
(hourly or more often), tested on past days. No machine-learning model: standard
statistics, so every number can be explained.

Three methods, each forecasting every hour of a day from data before that day:
  yesterday            the same hour the day before (later days: the last full day)
  same weekday + level median of the same weekday and hour over the previous 4 weeks,
                       shifted by the gap between the last full day's actual average and
                       what that median expected for it
  seasonal smoothing   additive Holt-Winters with a daily pattern (alpha 0.2, gamma 0.1)

Adaptive blend (the forecast used): every day the three are weighted by 1 / error^2 over
the previous 7 days, so the method that has been right lately counts most. Only past
days are used - nothing is tuned on the days it is tested on.

Testing:
  error    on the last 28 full days, and month by month over the last 6 months,
           against "yesterday" as the plain benchmark
  range    98% of the errors over the 90 days before the test window; the share of test
           readings inside it (coverage) shows whether the range holds (on La-Z-Boy:
           97-100% over 6 test months, about 98.8% on average)
  On 18 months of La-Z-Boy AHU1 data the blend's error was 6% below "yesterday"
  (10% over the last 6 months); each single method alone was not better than "yesterday".

Errors are measured on the readings themselves (hourly forecasts interpolated to each
reading's time), so they compare with the spread of the data.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

LEAD_DAYS = 7
RANGE_Q = 0.98
HW_ALPHAS = (0.05, 0.1, 0.2, 0.35)
HW_GAMMAS = (0.05, 0.1, 0.25)
LEVEL_SHRINK = (0.0, 0.5, 1.0)
HW_DAILY = (0.2, 0.1)          # alpha, gamma of the daily seasonal smoothing
WEIGHT_DAYS = 7                # adaptive weights: errors of the previous 7 days


def _r(x, n=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if not math.isfinite(x) else round(x, n)


# ------------------------------------------------------------------ hourly series
def hourly_series(d: pd.DataFrame) -> pd.Series:
    """Hourly means on a regular hourly grid starting at midnight; gaps of up to
    3 hours interpolated, longer gaps left empty."""
    s = d.set_index("ts")["v"].resample("1h").mean()
    start = s.index.min().normalize()
    end = s.index.max().normalize() + pd.Timedelta(hours=23)
    s = s.reindex(pd.date_range(start, end, freq="1h", unit="ns"))
    return s.interpolate(limit=3, limit_area="inside")


# ------------------------------------------------------------------ methods
def _shift(y: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(y), np.nan)
    if k < len(y):
        out[k:] = y[:-k] if k else y
    return out


def f_yesterday(y: np.ndarray, lead: int) -> np.ndarray:
    """Forecast for each hour from an origin `lead` days earlier: the same hour on the
    day before the origin (the last full day the forecaster had)."""
    return _shift(y, 24 * lead)


def f_weekday(y: np.ndarray, lead: int) -> np.ndarray:
    """Median of the same weekday and hour over the 4 previous weeks (valid for leads up to 7 days)."""
    if lead > 7:
        return np.full(len(y), np.nan)
    stack = np.vstack([_shift(y, 168 * j) for j in range(1, 5)])
    cnt = np.isfinite(stack).sum(axis=0)
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            med = np.nanmedian(stack, axis=0)
    return np.where(cnt >= 2, med, np.nan)


def f_weekday_level(y: np.ndarray, lead: int, shrink: float) -> np.ndarray:
    """Same weekday, shifted by shrink x (actual - expected) averaged over the day before the origin."""
    base = f_weekday(y, lead)
    if shrink == 0:
        return base
    # the last full day the forecaster had: lead days before the forecast day
    base1 = f_weekday(y, 1)                       # what "same weekday" expected for that day
    gap = y - base1
    day = np.arange(len(y)) // 24
    nd = day.max() + 1
    with np.errstate(all="ignore"):
        g = pd.Series(gap).groupby(day).mean().reindex(range(nd)).to_numpy()
    corr = np.full(len(y), np.nan)
    src = day - lead                              # the day before the origin
    ok = src >= 0
    corr[ok] = g[src[ok]]
    return base + shrink * np.nan_to_num(corr, nan=0.0)


def holt_winters(y: np.ndarray, m: int, alpha: float, gamma: float, origins: np.ndarray, horizon: int):
    """Additive Holt-Winters without trend. Returns the one-step fit error (MAE) and, for
    each origin index (a midnight), the forecast for the next `horizon` hours."""
    n = len(y)
    first = np.flatnonzero(np.isfinite(y))
    if len(first) < 2 * m:
        return np.inf, {}
    i0 = first[0]
    init = y[i0:i0 + 2 * m]
    if np.isnan(init).mean() > 0.5:
        return np.inf, {}
    lvl = float(np.nanmean(init))
    seas = np.zeros(m)
    for k in range(m):
        vals = init[k::m]
        vals = vals[np.isfinite(vals)]
        seas[(i0 + k) % m] = (vals.mean() - lvl) if len(vals) else 0.0
    want = set(int(o) for o in origins)
    out = {}
    err_sum, err_n = 0.0, 0
    for i in range(i0, n):
        if i in want:                              # forecast made at the start of hour i
            idx = (i + np.arange(horizon)) % m
            out[i] = lvl + seas[idx]
        pred = lvl + seas[i % m]
        x = y[i]
        if not math.isfinite(x):
            continue                               # missing hour: keep the state
        if i >= i0 + 2 * m:
            err_sum += abs(x - pred); err_n += 1
        old_s = seas[i % m]
        new_lvl = alpha * (x - old_s) + (1 - alpha) * lvl
        seas[i % m] = gamma * (x - new_lvl) + (1 - gamma) * old_s
        lvl = new_lvl
    if n in want:                                  # forecast made after the last hour
        out[n] = lvl + seas[(n + np.arange(horizon)) % m]
    return (err_sum / err_n if err_n else np.inf), out


def hw_leads(y: np.ndarray, m: int, alpha: float, gamma: float, leads=range(1, LEAD_DAYS + 1)):
    """Hourly forecasts by lead day: arr[lead][t] = forecast for hour t made at midnight
    of the day `lead` days earlier (lead 1 = the same day's midnight)."""
    n = len(y)
    origins = np.arange(0, n, 24)
    fit, fc = holt_winters(y, m, alpha, gamma, origins, 24 * LEAD_DAYS)
    arr = {L: np.full(n, np.nan) for L in leads}
    for o, f in fc.items():
        for L in leads:
            a = o + 24 * (L - 1)
            b = min(a + 24, n)
            if a < n:
                arr[L][a:b] = f[24 * (L - 1): 24 * (L - 1) + (b - a)]
    return fit, arr


# ------------------------------------------------------------------ testing
def _reading_errors(hours: pd.DatetimeIndex, f: np.ndarray, d: pd.DataFrame, mask_days) -> np.ndarray:
    """Absolute errors at the readings: hourly forecast interpolated to each reading's
    time (hour centres); only readings whose day is in mask_days."""
    centers = (hours + pd.Timedelta(minutes=30)).as_unit("ns").asi8.astype(float)
    ok = np.isfinite(f)
    if ok.sum() < 2:
        return np.array([])
    t = d.ts.to_numpy("datetime64[ns]").astype("int64").astype(float)
    pred = np.interp(t, centers[ok], f[ok], left=np.nan, right=np.nan)
    # do not bridge long stretches without a forecast
    hour_idx = np.clip(((t - centers[0] + 1.8e12) // 3.6e12).astype(int), 0, len(f) - 1)
    pred[~np.isfinite(f[hour_idx])] = np.nan
    sel = d.ts.dt.normalize().isin(mask_days).to_numpy()
    e = np.abs(d.v.to_numpy(float) - pred)[sel]
    return e[np.isfinite(e)]


def _pred_at_readings(hours, f, d):
    centers = (hours + pd.Timedelta(minutes=30)).as_unit("ns").asi8.astype(float)
    ok = np.isfinite(f)
    t = d.ts.to_numpy("datetime64[ns]").astype("int64").astype(float)
    if ok.sum() < 2:
        return np.full(len(d), np.nan)
    pred = np.interp(t, centers[ok], f[ok], left=np.nan, right=np.nan)
    hour_idx = np.clip(((t - centers[0] + 1.8e12) // 3.6e12).astype(int), 0, len(f) - 1)
    pred[~np.isfinite(f[hour_idx])] = np.nan
    return pred


def _day_errors(y: np.ndarray, f: np.ndarray) -> np.ndarray:
    day = np.arange(len(y)) // 24
    nd = int(day.max()) + 1 if len(day) else 0
    with np.errstate(all="ignore"):
        return pd.Series(np.abs(y - f)).groupby(day).mean().reindex(range(nd)).to_numpy()


def adaptive_weights(y: np.ndarray, base1: dict, k: int = WEIGHT_DAYS) -> np.ndarray:
    """weights[D, j]: weight of method j for a forecast made at the start of day D, from
    the mean hourly error of each method's day-ahead forecast over days D-k .. D-1."""
    names = list(base1)
    errs = np.vstack([_day_errors(y, base1[n]) for n in names])      # methods x days
    nd = errs.shape[1]
    w = np.full((nd, len(names)), np.nan)
    for D in range(nd):
        if D < 1:
            continue
        seg = errs[:, max(0, D - k):D]
        with np.errstate(all="ignore"):
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                mae = np.nanmean(seg, axis=1)
        ok = np.isfinite(mae) & (mae > 0)
        if ok.sum() == 0:
            continue
        inv = np.where(ok, 1.0 / np.where(ok, mae, 1.0) ** 2, 0.0)
        w[D] = inv / inv.sum()
    return w


def combine(parts: list, weights: np.ndarray) -> np.ndarray:
    """Weighted average of the parts (hours), skipping a part that has no value at an hour."""
    P = np.vstack(parts)                                            # methods x hours
    W = np.repeat(weights.T, 24, axis=1)[:, :P.shape[1]] if weights.ndim == 2 else weights[:, None]
    ok = np.isfinite(P) & np.isfinite(W)
    num = np.where(ok, P * np.nan_to_num(W), 0).sum(axis=0)
    den = np.where(ok, np.nan_to_num(W), 0).sum(axis=0)
    with np.errstate(all="ignore"):
        return np.where(den > 0, num / np.where(den > 0, den, 1), np.nan)


def forecast_v2(d: pd.DataFrame, interval: float, units: str = "") -> dict | None:
    """Tested day-ahead and 7-day forecast for sub-daily data, or None when there is
    too little history (the caller then uses the simple forecast)."""
    if not interval or interval > 60:
        return None
    s = hourly_series(d)
    hours = s.index
    y = s.to_numpy(float)
    n = len(y)
    first = hours[0]
    last_full = d.ts.max().normalize() - pd.Timedelta(days=1)       # last complete day
    span = (last_full - first.normalize()).days
    win = 28 if span >= 7 * 13 else 14 if span >= 7 * 7 else 0
    if not win:
        return None
    test_days = pd.date_range(last_full - pd.Timedelta(days=win - 1), last_full, freq="D")
    # range: 98% of the errors over the 90 days before the test window (fewer when history is short)
    nb = 90 if span >= win + 90 + 35 else 56 if span >= win + 56 + 35 else win
    band_days = pd.date_range(test_days[0] - pd.Timedelta(days=nb), test_days[0] - pd.Timedelta(days=1), freq="D")
    names = ["yesterday", "same weekday + level", "seasonal smoothing"]

    # ---- base forecasts by lead day
    _, hw = hw_leads(y, 24, *HW_DAILY)
    def base(L):
        return [f_yesterday(y, L), f_weekday_level(y, L, 1.0), hw[L]]
    w = adaptive_weights(y, dict(zip(names, base(1))))
    def blended(L):
        # a forecast for day D at lead L is made at the start of day D-(L-1): use that day's weights
        nd = w.shape[0]
        shifted = np.full_like(w, np.nan)
        if L - 1 < nd:
            shifted[L - 1:] = w[:nd - (L - 1)]
        return combine(base(L), shifted)
    blend1 = blended(1)

    # ---- errors: last window, and month by month over 6 months
    cands = dict(zip(names, base(1))); cands["adaptive blend"] = blend1
    test_err = {k: _reading_errors(hours, f, d, test_days) for k, f in cands.items()}
    te = test_err["adaptive blend"]
    if len(te) < 50:
        return None
    band_err = _reading_errors(hours, blend1, d, band_days)
    band = float(np.quantile(band_err if len(band_err) > 50 else te, RANGE_Q))
    coverage = 100 * float(np.mean(te <= band))
    naive = test_err["yesterday"]
    monthly_rows = []
    for mth in pd.period_range(end=last_full.to_period("M"), periods=6, freq="M"):
        dd = pd.date_range(max(mth.start_time, first.normalize() + pd.Timedelta(days=35)), min(mth.end_time.normalize(), last_full))
        if not len(dd):
            continue
        eb = _reading_errors(hours, blend1, d, dd); ey = _reading_errors(hours, cands["yesterday"], d, dd)
        if len(eb) > 50 and len(ey) > 50:
            monthly_rows.append({"month": mth.strftime("%b %Y"), "blend_error": _r(eb.mean()), "yesterday_error": _r(ey.mean())})
    six_b = np.mean([r["blend_error"] for r in monthly_rows]) if monthly_rows else float("nan")
    six_y = np.mean([r["yesterday_error"] for r in monthly_rows]) if monthly_rows else float("nan")

    # ---- error and range by lead day
    horizon, lead_bands = [], {}
    for L in range(1, LEAD_DAYS + 1):
        f = blended(L)
        eb_ = _reading_errors(hours, f, d, band_days)
        ets = _reading_errors(hours, f, d, test_days)
        if len(eb_) > 50 and len(ets) > 50:
            lead_bands[L] = float(np.quantile(eb_, RANGE_Q))
            horizon.append({"day": L, "typical_error": _r(ets.mean()), "range_plus_minus": _r(lead_bands[L]),
                            "coverage_pct": _r(100 * np.mean(ets <= lead_bands[L]), 1)})

    # ---- forecast from the end of the data (only readings up to the end are known)
    end = d.ts.max()
    start = (end + pd.Timedelta(hours=1)).floor("h")
    fut_hours = pd.date_range(start, periods=24 * LEAD_DAYS, freq="1h", unit="ns")
    ext = hours.append(pd.date_range(hours[-1] + pd.Timedelta(hours=1), fut_hours[-1], freq="1h", unit="ns"))
    yk = np.r_[y, np.full(len(ext) - n, np.nan)]
    yk[ext > end.floor("h")] = np.nan
    pos = ext.get_indexer(fut_hours)
    known = np.flatnonzero(np.isfinite(yk))
    i_end = int(known[-1]) + 1
    # yesterday: the last 24 known hours, by hour of day
    last24 = {ext[i].hour: yk[i] for i in known[-24:]}
    f_y = np.array([last24.get(h, np.nan) for h in fut_hours.hour])
    # same weekday + level
    def wk_at(t):
        vals = []
        for j in range(1, 6):
            i = ext.get_indexer([t - pd.Timedelta(days=7 * j)])[0]
            if i >= 0 and math.isfinite(yk[i]):
                vals.append(yk[i])
            if len(vals) == 4:
                break
        return float(np.median(vals)) if len(vals) >= 2 else np.nan
    f_w = np.array([wk_at(t) for t in fut_hours])
    lastday = [i for i in known if ext[i] > end - pd.Timedelta(days=1)]
    exp_last = np.array([wk_at(ext[i]) for i in lastday])
    gap = np.nanmean(yk[lastday] - exp_last) if len(lastday) else np.nan
    f_w = f_w + (gap if math.isfinite(gap) else 0.0)
    # seasonal smoothing from the end
    _, fc = holt_winters(yk[:i_end], 24, *HW_DAILY, np.array([i_end]), int(pos[-1] - i_end + 1))
    fh = fc.get(i_end)
    f_h = np.array([fh[p - i_end] if fh is not None and 0 <= p - i_end < len(fh) else np.nan for p in pos])
    # weights from the last 7 full days
    w_now = w[-1] if np.isfinite(w[-1]).all() else w[np.isfinite(w).all(axis=1)][-1]
    fut = combine([f_y, f_w, f_h], w_now)

    nxt = [{"time": fut_hours[k].strftime("%Y-%m-%d %H:00"), "expected": _r(fut[k]), "low": _r(fut[k] - band), "high": _r(fut[k] + band)}
           for k in range(24) if math.isfinite(fut[k])]
    week = []
    for L in range(1, LEAD_DAYS + 1):
        seg = fut[24 * (L - 1): 24 * L]
        seg = seg[np.isfinite(seg)]
        if len(seg):
            week.append({"day": L, "from": fut_hours[24 * (L - 1)].strftime("%Y-%m-%d %H:00"), "average": _r(seg.mean()),
                         "low": _r(seg.min()), "high": _r(seg.max()), "range_plus_minus": _r(lead_bands.get(L, band))})

    return {"available": True, "engine": "tested", "method": "adaptive blend",
            "typical_error": _r(te.mean()), "range_plus_minus": _r(band),
            "methods_error": {k: _r(v.mean()) for k, v in test_err.items() if len(v)},
            "weights_now": {k: _r(x, 2) for k, x in zip(names, w_now)},
            "backtest": {"test_days": int(len(test_days)), "test_from": str(test_days[0].date()), "test_to": str(test_days[-1].date()),
                         "range_days": int(len(band_days)), "coverage_pct": _r(coverage, 1), "target_pct": int(RANGE_Q * 100),
                         "naive_error": _r(naive.mean()) if len(naive) else None,
                         "improvement_pct": _r(100 * (1 - te.mean() / naive.mean()), 1) if len(naive) else None,
                         "six_months_error": _r(six_b), "six_months_naive_error": _r(six_y),
                         "six_months_improvement_pct": _r(100 * (1 - six_b / six_y), 1) if math.isfinite(six_y) and six_y > 0 else None,
                         "monthly": monthly_rows},
            "settings": {"weight_days": WEIGHT_DAYS, "seasonal_smoothing": {"alpha": HW_DAILY[0], "gamma": HW_DAILY[1], "season_hours": 24}},
            "horizon": horizon, "week": week, "next": nxt, "units": units,
            "_pred_readings": _pred_at_readings(hours, blend1, d)}


# ------------------------------------------------------------------ wording for reports
def describe(fc: dict, u: str = "") -> str:
    """One paragraph on how the forecast is made and how good it is (both engines)."""
    if not fc.get("available"):
        return fc.get("reason") or "Not enough history for a forecast."
    if fc.get("engine") == "tested":
        bt = fc.get("backtest") or {}
        txt = (f"Adaptive blend of three methods (same hour yesterday, same weekday + level, seasonal smoothing), "
               f"weighted every day by how accurate each was over the previous {(fc.get('settings') or {}).get('weight_days', 7)} days. "
               f"Tested on the last {bt.get('test_days')} days ({bt.get('test_from')} to {bt.get('test_to')}): typical error "
               f"{fc['typical_error']}{u}")
        if bt.get("naive_error") is not None and bt.get("improvement_pct") is not None:
            txt += f" against {bt['naive_error']}{u} for 'same hour yesterday' alone ({bt['improvement_pct']:+g}% better)"
        if bt.get("six_months_improvement_pct") is not None:
            txt += f"; over the last 6 months {bt['six_months_improvement_pct']:+g}% better"
        txt += (f". Expected range ±{fc['range_plus_minus']}{u} (98% of the errors in the {bt.get('range_days')} days before the test) "
                f"held {bt.get('coverage_pct')}% of the test readings.")
        return txt.replace("+-", "-")
    return (f"Method: {fc.get('method')} - the method with the smallest error over the last 28 days (typical error "
            f"{fc['typical_error']}{u}). Expected range ±{fc['range_plus_minus']}{u}, which held 98% of the last 28 days.")
