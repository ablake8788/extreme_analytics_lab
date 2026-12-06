"""
due_diligence.py - "Due diligence report": proves the analysis is right and
says how far the results can be trusted.

1. Calculation checks: every result column is recalculated here with separate
   code written from the framework rules (it does not call
   extreme_change_engine) and compared value by value with the engine.
2. Data quality checks: runs of zero readings, flat (stuck) readings, time
   gaps, duplicate times, negative values, negative lower limits, and
   whether the reading interval suits the hour-of-day parts of the AI report.
3. Findings with priority, recommendations and a final conclusion, written as
   a Word document (python-docx, same look as the other reports).

build_due_diligence(timestamps, values, result, ext, chg, weights, ...) -> (docx bytes, summary dict)
"""
from __future__ import annotations

import math
from dataclasses import replace, dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from app.services.report_docx import Builder, MUTED, _bottom_rule, _run, _shade

GREEN, YELLOW, RED, GREY = "E6F4EA", "FEF7E0", "FCE8E6", "F1F3F4"
PRIORITY_FILL = {"High": RED, "Medium": YELLOW, "Low": GREY}


@dataclass
class Check:
    area: str
    name: str
    detail: str
    ok: bool
    note: str = ""            # shown instead of Match / Differs (e.g. "Expected")


@dataclass
class Finding:
    priority: str             # High | Medium | Low
    title: str
    lines: list = field(default_factory=list)


# =============================================================== recalculation
def _roll(a: np.ndarray, w: int, fn, how: str | None = None) -> np.ndarray:
    """fn over the last w values (NaN ignored, at least 2 values) - like a
    trailing window with min_periods=2.
    how = "mean" | "std" | "mad" computes full windows without missing values
    all at once (the same formula: mean; two-pass sample standard deviation;
    median absolute deviation from the median); the first w-1 positions and any
    window with a missing value still go through fn one by one."""
    a = np.asarray(a, float)
    n = len(a)
    out = np.full(n, np.nan)
    done = np.zeros(n, bool)
    if how in ("mean", "std", "mad") and w >= 2 and n >= w:
        from numpy.lib.stride_tricks import sliding_window_view
        view = sliding_window_view(a, w)                       # row j = a[j : j + w] -> position j + w - 1
        finite_rows = np.isfinite(view).all(axis=1)
        step = max(1, 4_000_000 // w)                          # keep memory small for long windows
        for s0 in range(0, len(view), step):
            blk = view[s0: s0 + step]
            ok = finite_rows[s0: s0 + step]
            if not ok.any():
                continue
            v = blk[ok]
            if how == "mean":
                r = v.mean(axis=1)
            elif how == "std":
                m = v.mean(axis=1)
                r = np.sqrt(((v - m[:, None]) ** 2).sum(axis=1) / (w - 1))
            else:
                med = np.median(v, axis=1)
                r = np.median(np.abs(v - med[:, None]), axis=1)
            pos = np.flatnonzero(ok) + s0 + w - 1
            out[pos] = r
            done[pos] = True
    for i in np.flatnonzero(~done):
        win = a[max(0, i - w + 1): i + 1]
        win = win[np.isfinite(win)]
        if len(win) >= 2:
            out[i] = fn(win)
    return out


def _std1(v):
    return float(np.std(v, ddof=1))


FLAT_REL = 1e-7     # a spread below 1e-7 x the level is rounding noise: the window is flat


def _pd_roll(x, w, how):
    r = pd.Series(x).rolling(w, min_periods=2)
    return (r.mean() if how == "mean" else r.std()).to_numpy(float)


def _same_time(x: np.ndarray, times, p):
    """Same-time baseline recalculated independently with numpy (binary search for
    the reading nearest to t - k weeks, then a loop over the time window for the
    spread) - a different algorithm from the engine's pandas merge / rolling."""
    t = pd.to_datetime(pd.Series(list(times)), errors="coerce")
    if getattr(t.dt, "tz", None) is not None:
        t = t.dt.tz_localize(None)
    tn = t.to_numpy("datetime64[ns]").astype("int64").astype(float)   # ns
    n = len(x)
    bad_t = t.isna().to_numpy()
    order = np.argsort(np.where(bad_t, np.inf, tn), kind="stable")
    good_sorted = order[~bad_t[order]]
    st = tn[good_sorted]
    d = np.diff(st) / 6e10
    d = d[d > 0]
    step = float(np.median(d)) if len(d) else 1440.0
    tol = max(step / 2.0, 0.5) * 6e10
    fin = np.isfinite(x[good_sorted])
    rt, rv = st[fin], x[good_sorted][fin]                 # reference readings, sorted by time
    week = 7 * 86400e9
    weeks = max(int(p.same_time_weeks), 1)
    centre = np.full(n, np.nan)
    for i in range(n):
        if bad_t[i]:
            continue
        vals = []
        for k in range(1, weeks + 1):
            target = tn[i] - k * week
            j = int(np.searchsorted(rt, target))
            best = None
            for c in (j - 1, j):
                if 0 <= c < len(rt):
                    dist = abs(rt[c] - target)
                    if dist <= tol and (best is None or dist < best[0]):
                        best = (dist, c)
            if best is not None:
                vals.append(rv[best[1]])
        if len(vals) >= 2:
            centre[i] = float(np.median(vals))
    resid = np.abs(x - centre)
    span = p.same_time_spread_days * 86400e9
    minp = int(max(3, round(1440.0 / step if step > 0 else 1)))
    spread = np.full(n, np.nan)
    rs = resid[good_sorted]
    for pos, i in enumerate(good_sorted):
        a = int(np.searchsorted(st, st[pos] - span, side="right"))
        win = rs[a: pos + 1]
        win = win[np.isfinite(win)]
        if len(win) >= minp:
            spread[i] = 1.4826 * float(np.median(win))
    safe = np.where(spread == 0, np.nan, spread)
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (x - centre) / safe
    return centre, spread, centre + p.k_e * safe, centre - p.k_e * safe, z


def _baseline(x: np.ndarray, p, times=None):
    """Centre, spread, limits and Z. The rolling mean / standard deviation use the
    standard pandas routines (the same floating-point behaviour as the engine, so
    rounding noise cannot create false differences); they are cross-checked
    separately with a two-pass numpy calculation in spread_crosscheck()."""
    m = p.baseline_method
    if m == "sametime":
        if times is None:
            raise ValueError("The same-time baseline needs the reading times.")
        return _same_time(x, times, p)
    if m in ("bollinger", "ewma"):
        ma = (_pd_roll(x, p.window, "mean") if m == "bollinger"
              else pd.Series(x).ewm(alpha=p.ewma_alpha, adjust=False).mean().to_numpy(float))
        sd = _pd_roll(x, p.window, "std")
        with np.errstate(divide="ignore", invalid="ignore"):
            z = (x - ma) / sd
        return ma, sd, ma + p.k_e * sd, ma - p.k_e * sd, z
    if m == "mad":
        med = pd.Series(x).expanding(min_periods=2).median().to_numpy()
        mad = _roll(x, p.window, lambda v: float(np.median(np.abs(v - np.median(v)))), "mad")
        safe = np.where(mad == 0, np.nan, mad)
        with np.errstate(divide="ignore", invalid="ignore"):
            z = 0.6745 * (x - med) / safe
        return med, mad, med + p.k_e / 0.6745 * safe, med - p.k_e / 0.6745 * safe, z
    fin = x[np.isfinite(x)]
    mean, sd = float(np.mean(fin)), float(np.std(fin, ddof=1))
    if m == "percentile":
        up, lo = np.quantile(fin, 1 - p.percentile_p), np.quantile(fin, p.percentile_p)
    elif m == "iqr":
        q1, q3 = np.quantile(fin, 0.25), np.quantile(fin, 0.75)
        up, lo = q3 + p.k_iqr * (q3 - q1), q1 - p.k_iqr * (q3 - q1)
    else:
        raise ValueError(f"Unknown baseline method: {m}")
    z = (x - mean) / sd if sd else x * 0
    n = len(x)
    return np.full(n, mean), np.full(n, sd), np.full(n, up), np.full(n, lo), z


def _states(z, flag, p):
    n = len(z)
    st, cnt, mz = [""] * n, np.zeros(n, int), np.full(n, np.nan)
    inev, c, zs, out = False, 0, [], 0
    for i in range(n):
        zi = z[i]
        cont = (not np.isnan(zi)) and abs(zi) >= p.k_p      # +-inf (zero spread) still counts
        if not inev:
            if flag[i]:
                inev, c, zs, out = True, 1, [abs(zi)], 0
                st[i] = "Extreme triggered"
            else:
                c = 0
                st[i] = "Normal"
        elif cont:
            out = 0; c += 1; zs.append(abs(zi))
            m = float(np.nanmean(zs))
            st[i] = ("Confirmed/Materialized Shift" if c >= p.n_m and m >= p.k_m
                     else "Persistent" if c >= p.n_p else "Extreme/elevated")
        else:
            out += 1
            if out >= p.n_exit:
                st[i] = "Persistence ends"
                inev, c, zs = False, 0, []
            else:
                c += 1; zs.append(abs(zi))
                st[i] = "Persistent" if c >= p.n_p else "Extreme/elevated"
        cnt[i] = c
        if inev:
            mz[i] = float(np.nanmean(zs)) if zs else np.nan
    return np.array(st), cnt, mz


def recalculate(values, gap_minutes, ext, chg, w, timestamps=None) -> pd.DataFrame:
    """Independent recalculation of the analysis (positions = readings kept).
    timestamps (all readings, as in the file) are needed for the same-time baseline."""
    x_all = np.asarray(values, float)
    step = np.asarray(gap_minutes, float) if gap_minutes is not None else np.full(len(x_all), np.nan)
    keep = np.ones(len(x_all), bool)
    if ext.max_gap_minutes and ext.max_gap_minutes > 0 and np.isfinite(step).any():
        if float(np.nanmedian(step)) < ext.max_gap_minutes:
            keep = ~(np.nan_to_num(step, nan=0.0) > ext.max_gap_minutes)
    x = x_all[keep]
    times = None if timestamps is None else list(pd.Series(list(timestamps))[keep])
    ma, sd, up, lo, z = _baseline(x, ext, times)
    if ext.baseline_method in ("percentile", "iqr"):
        flag = (x > up) | (x < lo)
    else:
        flag = np.nan_to_num(np.abs(z), nan=0.0) >= ext.k_e
    direction = np.where(x > up, "upper", np.where(x < lo, "lower", "none"))
    st, cnt, mz = _states(z, flag, ext)

    h = chg.roc_window
    roc = np.full(len(x), np.nan)
    roc[h:] = (x[h:] - x[:-h]) / h
    rm = _pd_roll(roc, chg.roc_baseline_window, "mean"); rs = _pd_roll(roc, chg.roc_baseline_window, "std")
    with np.errstate(divide="ignore", invalid="ignore"):
        rz = (roc - rm) / rs
    ab = np.nan_to_num(np.abs(rz), nan=0.0) >= chg.roc_k
    freq = np.array([ab[max(0, i - chg.frequency_window + 1): i + 1].sum() for i in range(len(x))], float)
    mat_change = ab & (freq >= chg.frequency_min_count)
    mat_extreme = flag & (cnt >= ext.n_p)
    zs = np.nan_to_num(np.minimum(np.abs(z) / ext.k_e, 3) / 3)
    score = (w.w_magnitude * zs + w.w_duration * np.minimum(cnt / ext.n_m, 1)
             + w.w_frequency * np.minimum(freq / max(ext.n_m, 1), 1))
    return pd.DataFrame({
        "Value": x, "MovingAverage": ma, "RollingStdDev": sd, "UpperLimit": up, "LowerLimit": lo,
        "ZScore": z, "ExtremeFlag": flag, "ExtremeDirection": direction, "State": st,
        "PersistenceCount": cnt, "MeanZ_event": mz, "ROC": roc, "ROC_MeanBaseline": rm,
        "ROC_StdDev": rs, "ROC_ZScore": rz, "AbnormalChangeFlag": ab, "FrequencyCount": freq,
        "MaterialChangeFlag": mat_change, "MaterialExtremeFlag": mat_extreme,
        "ConfirmedShiftFlag": st == "Confirmed/Materialized Shift", "MaterialityScore": np.round(score, 4),
    })


def _differs(a, b, numeric=True, scale=1.0) -> int:
    """Values that differ. Numbers are compared with a tolerance of 1e-7 relative,
    and 1e-7 of the data's level absolute (rounding noise of running sums)."""
    if numeric:
        a = pd.to_numeric(pd.Series(a), errors="coerce").to_numpy(float)
        b = pd.to_numeric(pd.Series(b), errors="coerce").to_numpy(float)
        atol = max(1e-6, FLAT_REL * scale)
        same = np.isclose(a, b, rtol=1e-7, atol=atol) | (np.isnan(a) & np.isnan(b)) | ((a == b) & np.isinf(a))
        return int((~same).sum())
    return int((np.asarray(a).astype(str) != np.asarray(b).astype(str)).sum())


def spread_crosscheck(x: np.ndarray, ext):
    """Rolling mean / standard deviation recalculated with a two-pass numpy
    algorithm. Returns (max relative difference, numpy spread)."""
    if ext.baseline_method not in ("bollinger", "ewma"):
        return 0.0, None
    sd_np = _roll(x, ext.window, _std1, "std")
    ma_np = _roll(x, ext.window, np.mean, "mean")
    sd_pd, ma_pd = _pd_roll(x, ext.window, "std"), _pd_roll(x, ext.window, "mean")
    fin = np.abs(x[np.isfinite(x)]); scale = max(1.0, float(np.median(fin))) if len(fin) else 1.0
    diff = np.nanmax(np.r_[np.abs(sd_np - sd_pd), np.abs(ma_np - ma_pd), 0.0]) / scale
    return float(diff), sd_np


def flat_windows(x, table, ext, sd_np):
    """Readings whose baseline window is flat (all values equal, spread 0). Z is
    undefined there; the engine's Z then depends on rounding noise."""
    if sd_np is None or "ZScore" not in table:
        return 0, 0, 0
    fin = np.abs(x[np.isfinite(x)]); scale = max(1.0, float(np.median(fin))) if len(fin) else 1.0
    flat = np.isfinite(sd_np) & (sd_np <= FLAT_REL * scale)
    z = pd.to_numeric(table["ZScore"], errors="coerce").to_numpy(float)
    noisy = flat & np.isfinite(z) & (np.abs(z) > 0)
    flagged = flat & table["ExtremeFlag"].fillna(False).astype(bool).to_numpy() if "ExtremeFlag" in table else flat & False
    return int(flat.sum()), int((noisy | flagged).sum()), int(flagged.sum())


def calculation_checks(table: pd.DataFrame, mine: pd.DataFrame, summary: dict, ext) -> list[Check]:
    t = table.loc[:, ~table.columns.duplicated(keep="last")].reset_index(drop=True)
    checks: list[Check] = []
    if len(t) != len(mine):
        return [Check("Readings", "Readings used", f"engine {len(t):,}, recalculation {len(mine):,}", False)]
    n = len(t)
    fin = np.abs(mine["Value"].to_numpy(float)); fin = fin[np.isfinite(fin)]
    scale = float(np.median(fin)) if len(fin) else 1.0

    def num(area, name, cols, detail):
        bad = sum(_differs(t[c], mine[c], scale=scale if c not in ("ZScore", "ROC_ZScore", "MeanZ_event", "MaterialityScore") else 1.0)
                  for c in cols if c in t.columns)
        checks.append(Check(area, name, detail, bad == 0, "" if bad == 0 else f"{bad:,} values differ"))

    def cat(area, name, cols, detail, as_bool=False):
        bad = 0
        for c in cols:
            if c in t.columns:
                a = t[c].fillna(False).astype(bool) if as_bool else t[c]
                bad += _differs(a, mine[c], numeric=False)
        checks.append(Check(area, name, detail, bad == 0, "" if bad == 0 else f"{bad:,} values differ"))

    num("Readings", "Readings used (after Max time gap)", ["Value"], f"{n:,} readings")
    num("Extreme", "Baseline: moving average and spread", ["MovingAverage", "RollingStdDev"],
        (f"same weekday and time, previous {ext.same_time_weeks} weeks; spread over {ext.same_time_spread_days:g} days"
         if ext.baseline_method == "sametime" else f"{ext.baseline_method}, window {ext.window}"))
    rel, _ = spread_crosscheck(mine["Value"].to_numpy(float), ext)
    if ext.baseline_method in ("bollinger", "ewma"):
        checks.append(Check("Extreme", "Rolling statistics, second algorithm (two-pass)",
                            f"largest difference {rel:.1e} of the data level", rel <= 1e-6, "" if rel <= 1e-6 else "values differ"))
    num("Extreme", "Upper and lower limits", ["UpperLimit", "LowerLimit"], f"K_E {ext.k_e}")
    zmax = np.nanmax(np.abs(mine["ZScore"])) if np.isfinite(mine["ZScore"]).any() else float("nan")
    num("Extreme", "Z-score", ["ZScore"], f"max |Z| {zmax:.3f}")
    up, lo = int((mine.ExtremeDirection == "upper").sum()), int((mine.ExtremeDirection == "lower").sum())
    cat("Extreme", "Extreme flags", ["ExtremeFlag"], f"{int(mine.ExtremeFlag.sum()):,} flagged", as_bool=True)
    cat("Extreme", "Extreme direction", ["ExtremeDirection"], f"{up:,} upper, {lo:,} lower")
    ev = int((mine.State == "Extreme triggered").sum())
    cat("Persistence", "States", ["State"],
        f"{ev:,} events, {int((mine.State == 'Persistent').sum()):,} Persistent, "
        f"{int((mine.State == 'Confirmed/Materialized Shift').sum()):,} Confirmed")
    num("Persistence", "Persistence count and mean |Z|", ["PersistenceCount", "MeanZ_event"], f"K_P {ext.k_p}, N_P {ext.n_p}, N_M {ext.n_m}, K_M {ext.k_m}")
    num("Change", "Rate of change and its baseline", ["ROC", "ROC_MeanBaseline", "ROC_StdDev", "ROC_ZScore"], "ROC, mean, spread, Z")
    cat("Change", "Abnormal and material changes", ["AbnormalChangeFlag", "MaterialChangeFlag"],
        f"{int(mine.AbnormalChangeFlag.sum()):,} abnormal, {int(mine.MaterialChangeFlag.sum()):,} material", as_bool=True)
    num("Change", "Frequency count", ["FrequencyCount"], "trailing window")
    cat("Materiality", "Material extreme and Confirmed flags", ["MaterialExtremeFlag", "ConfirmedShiftFlag"],
        f"{int(mine.MaterialExtremeFlag.sum()):,} material extremes", as_bool=True)
    num("Materiality", "Materiality score", ["MaterialityScore"],
        f"highest {np.nanmax(mine.MaterialityScore) if n else 0:.2f}")
    s = summary or {}
    pairs = [("extreme_periods", int(mine.ExtremeFlag.sum())), ("persistent_periods", int((mine.State == "Persistent").sum())),
             ("confirmed_shift_periods", int(mine.ConfirmedShiftFlag.sum())), ("material_extreme_periods", int(mine.MaterialExtremeFlag.sum())),
             ("abnormal_change_periods", int(mine.AbnormalChangeFlag.sum())), ("material_change_periods", int(mine.MaterialChangeFlag.sum()))]
    bad = [k for k, v in pairs if k in s and int(s[k]) != v]
    checks.append(Check("Reports", "Report totals", " / ".join(str(v) for _, v in pairs), not bad,
                        "" if not bad else "differs: " + ", ".join(bad)))
    return checks


# ================================================================ data quality
def _runs(mask: np.ndarray, min_len: int):
    """(start, end) positions of runs of True at least min_len long."""
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j + 1 < n and mask[j + 1]:
                j += 1
            if j - i + 1 >= min_len:
                out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out


def _fmt_t(t) -> str:
    try:
        ts = pd.Timestamp(t)
        return ts.strftime("%Y-%m-%d") if ts.hour == 0 and ts.minute == 0 else ts.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(t)


def _fmt_n(v) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "-"
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.2f}"


def data_quality(ts, values, table, gap_minutes, ext, units="", ts_all=None, gap_all=None):
    t = pd.to_datetime(pd.Series(ts), errors="coerce")
    x = np.asarray(values, float)
    step = np.asarray(gap_minutes, float) if gap_minutes is not None else t.diff().dt.total_seconds().div(60).to_numpy()
    typical = float(np.nanmedian(step)) if np.isfinite(step).any() else float("nan")
    per_day = 1440 / typical if typical and math.isfinite(typical) and typical > 0 else 1
    res = ("daily or longer" if typical >= 1440 * 0.9 else "hourly" if typical >= 55
           else f"every {typical:g} minutes") if math.isfinite(typical) else "unknown"
    u = f" {units}" if units else ""
    checks, findings, info = [], [], {"typical_minutes": typical, "resolution": res}

    nonfinite = int((~np.isfinite(x)).sum())
    checks.append(Check("Data", "Blank or non-numeric values", f"{nonfinite:,}", nonfinite == 0, "" if nonfinite == 0 else "Issue"))
    dup = int(t.duplicated().sum())
    checks.append(Check("Data", "Duplicate timestamps", f"{dup:,}", dup == 0, "" if dup == 0 else "Issue"))
    if dup:
        findings.append(Finding("Medium", f"{dup:,} duplicate timestamps",
                                ["Two or more readings share the same time. Check the export; duplicates distort the rolling baseline."]))

    # zero runs
    zmin = 3 if per_day <= 1.5 else max(3, int(round(per_day / 4)))
    zero_runs = _runs(np.isfinite(x) & (x == 0), zmin)
    zero_n = sum(b - a + 1 for a, b in zero_runs)
    checks.append(Check("Data", f"Runs of zero readings ({zmin}+ in a row)",
                        f"{len(zero_runs)} run(s), {zero_n:,} readings", not zero_runs, "" if not zero_runs else "Issue"))
    info["zero_runs"] = zero_runs
    if zero_runs:
        lines = []
        for a, b in sorted(zero_runs, key=lambda r: r[0] - r[1])[:5]:
            lines.append(f"{_fmt_t(t.iloc[a])} to {_fmt_t(t.iloc[b])}: {b - a + 1:,} readings of exactly 0{u}.")
        lines.append("This is usually a meter or data-feed outage, not real values. The analysis treats the zeros as real: "
                     "they pull the baseline down, can create Persistent / Confirmed events, and the return to normal "
                     "afterwards can be flagged as an upper extreme.")
        findings.append(Finding("High", "Data outage: runs of zero readings", lines))

    # flat (stuck) readings, non-zero
    fmin = max(6, int(round(per_day / 4)))      # 6 readings, or a quarter of a day
    same = np.r_[False, np.isfinite(x[1:]) & (x[1:] == x[:-1]) & (x[1:] != 0)]
    flat = [(a - 1, b) for a, b in _runs(same, fmin - 1)]
    checks.append(Check("Data", f"Flat (unchanged) readings ({fmin}+ in a row)", f"{len(flat)} run(s)", not flat, "" if not flat else "Issue"))
    if flat:
        lines = [f"{_fmt_t(t.iloc[a])} to {_fmt_t(t.iloc[b])}: {b - a + 1:,} readings stuck at {_fmt_n(x[a])}{u}." for a, b in flat[:5]]
        lines.append("A value that does not move for this long usually means a stuck sensor or a value repeated by the export.")
        findings.append(Finding("Medium", "Flat (stuck) readings", lines))

    # time gaps: on every reading in the file (Max time gap may have removed the reading after a gap)
    if ts_all is not None:
        t_g = pd.to_datetime(pd.Series(ts_all), errors="coerce")
        s_g = np.asarray(gap_all, float) if gap_all is not None else t_g.diff().dt.total_seconds().div(60).to_numpy()
    else:
        t_g, s_g = t, step
    big = np.where(np.nan_to_num(s_g, nan=0) > 3 * typical)[0] if math.isfinite(typical) else np.array([], int)
    checks.append(Check("Data", "Time gaps (more than 3 reading intervals)", f"{len(big):,}", len(big) == 0, "" if len(big) == 0 else "Issue"))
    if len(big):
        top = sorted(big, key=lambda i: -s_g[i])[:5]
        lines = [f"{_fmt_t(t_g.iloc[i - 1])} to {_fmt_t(t_g.iloc[i])}: {s_g[i] / 60:,.1f} h without readings." for i in top]
        findings.append(Finding("Medium" if len(big) > 3 else "Low", f"{len(big):,} time gap(s) in the data", lines))
    dst = int(np.sum(np.isfinite(step) & (np.abs(step - typical) == 60) & (typical >= 1440 * 0.9)))
    if dst:
        checks.append(Check("Data", "Daylight-saving days", f"{dst} reading(s) 23 h or 25 h apart", True, "Expected"))

    # negatives
    neg = int(np.sum(np.isfinite(x) & (x < 0)))
    pos_series = np.nanmin(x) >= 0 if np.isfinite(x).any() else False
    checks.append(Check("Data", "Negative values", f"{neg:,}", True, "" if neg == 0 else "Note"))

    # negative lower limit for a non-negative series
    if pos_series and "LowerLimit" in table:
        ll = pd.to_numeric(table["LowerLimit"], errors="coerce").to_numpy(float)
        nl = int(np.sum(ll < 0))
        checks.append(Check("Results", "Lower limit below zero (series never negative)",
                            f"{nl:,} readings, lowest {_fmt_n(np.nanmin(ll))}{u}", nl == 0, "" if nl == 0 else "Note"))
        if nl:
            findings.append(Finding("Medium", "Lower limit below zero",
                                    [f"On {nl:,} readings the lower limit is below zero (lowest {_fmt_n(np.nanmin(ll))}{u}). "
                                     "That is correct for the method but impossible for this series, and it weakens detection of low readings."]))

    # effect of zero runs on the results
    if zero_runs and "State" in table and len(table) == len(x):
        st = table["State"].to_numpy()
        conf_in = sum(int(np.sum(st[a:b + 1] == "Confirmed/Materialized Shift")) for a, b in zero_runs)
        after = []
        for a, b in zero_runs:
            seg = slice(b + 1, min(len(x), b + 1 + ext.window))
            d = table["ExtremeDirection"].to_numpy()[seg]
            if np.any(d == "upper"):
                after.append(_fmt_t(t.iloc[b + 1 + int(np.argmax(d == "upper"))]))
        lines = []
        if conf_in:
            lines.append(f"{conf_in:,} Confirmed/Materialized Shift reading(s) fall inside the zero run(s).")
        if after:
            lines.append("Upper extremes right after a zero run (likely artefacts of the depressed baseline): " + ", ".join(after) + ".")
        if lines:
            findings.append(Finding("High", "Results affected by the outage", lines))

    # method suitability
    daily = math.isfinite(typical) and typical >= 1440 * 0.9
    checks.append(Check("Method", "Reading interval", f"{res} (typical {typical:g} min)" if math.isfinite(typical) else res, True, "Note"))
    win_h = ext.window * typical / 60 if math.isfinite(typical) else float("nan")
    win_txt = f"{ext.window} readings = {win_h / 24:,.1f} days" if win_h >= 48 else f"{ext.window} readings = {win_h:,.1f} hours"
    checks.append(Check("Method", "Baseline window covers", win_txt, True, "Note"))
    if daily:
        findings.append(Finding("High", "AI report: hour-of-day method does not suit daily data", [
            "With one reading per day the AI report's typical daily cycle, Day/Night split, schedule-transition hours and hour-of-day charts have no meaning.",
            "It compares every day with a single all-period typical value, so seasonal peaks appear as abnormalities. Use this report, the statistical report and the monthly figures instead."]))
    zero_dev_missed = False
    if zero_runs:
        # same rule as the AI report (results_facts): deviation from the typical value for the
        # hour of day, flagged when larger than 3 x MAD (scaled 1.4826) of those deviations
        d = pd.DataFrame({"v": x, "h": t.dt.hour.to_numpy()}).dropna()
        dev = d["v"] - d.groupby("h")["v"].transform("median")
        thr = 3 * float((dev - dev.median()).abs().median()) * 1.4826
        missed = [(a, b) for a, b in zero_runs if np.all(np.abs(dev.reindex(range(a, b + 1)).fillna(0)) <= thr)]
        zero_dev_missed = bool(missed)
        if zero_dev_missed:
            findings.append(Finding("High", "AI report does not list the outage", [
                f"The zero readings are closer to the typical value than the AI report's threshold (about {_fmt_n(thr)}{u}), "
                "so the outage does not appear among its abnormalities."]))
    info.update(daily=daily, zero_dev_missed=zero_dev_missed, per_day=per_day)
    return checks, findings, info


# ================================================================== document
def _result_cell(c: Check) -> tuple[str, str]:
    if c.note in ("Expected", "Note"):
        return c.note, GREY
    if c.note == "Issue":
        return "Issue", RED
    return ("Match", GREEN) if c.ok else ("Differs", RED)


def _checks(timestamps, values, result, ext, chg, weights, units=""):
    """Recalculation, calculation checks and data checks of one series -> (calc, dq_checks, findings, info, ts_k)."""
    table = result.table
    gap = result.gap_minutes
    mine = recalculate(values, gap, ext, chg, weights, timestamps=timestamps)
    calc = calculation_checks(table, mine, result.summary, ext)
    keep = result.keep if result.keep is not None else np.ones(len(values), bool)
    ts_k = list(pd.Series(list(timestamps))[keep])
    dq_checks, findings, info = data_quality(ts_k, np.asarray(values, float)[keep], table,
                                             None if gap is None else np.asarray(gap, float)[keep], ext, units,
                                             ts_all=list(timestamps), gap_all=gap)
    _, sd_np = spread_crosscheck(mine["Value"].to_numpy(float), ext)
    n_flat, n_noisy, n_flag = flat_windows(mine["Value"].to_numpy(float), table.reset_index(drop=True), ext, sd_np)
    if n_flat:
        dq_checks.append(Check("Results", "Readings with a flat baseline window (Z undefined)",
                               f"{n_flat:,} readings; {n_noisy:,} with a Z from rounding noise, {n_flag:,} flagged Extreme",
                               n_noisy == 0, "Note" if n_noisy == 0 else "Issue"))
        if n_noisy:
            findings.append(Finding("Medium", "Z-score undefined where the readings are flat", [
                f"On {n_flat:,} readings every value in the baseline window is the same (spread 0), so the Z-score is undefined. "
                f"On {n_noisy:,} of them the analysis still shows a Z-score, because it divides by a spread that is zero apart from floating-point rounding"
                + (f", and {n_flag:,} are flagged Extreme because of it." if n_flag else "."),
                "These readings are usually a stuck sensor or repeated values (see the flat-readings finding). "
                "Treat their Z-scores, and any Extreme flags on them, as not meaningful."]))
    return calc, dq_checks, findings, info, ts_k


def _merge_info(infos: list) -> dict:
    out = dict(infos[0])
    out["daily"] = any(i.get("daily") for i in infos)
    out["resolution"] = "; ".join(dict.fromkeys(str(i.get("resolution") or "") for i in infos if i.get("resolution")))
    zr = [i.get("zero_runs") for i in infos if i.get("zero_runs")]
    out["zero_runs"] = (sum(zr, []) if all(isinstance(z, list) for z in zr) else sum(int(z) for z in zr)) if zr else infos[0].get("zero_runs")
    return out


def build_due_diligence(timestamps, values, result, ext, chg, weights, *, location="", units="",
                        source_name="", value_column="Value", chart_png: bytes | None = None,
                        generated: datetime | None = None) -> tuple[bytes, dict]:
    table = result.table
    from app.services.extreme_change_engine import split_by_group
    parts = split_by_group(timestamps, values, result)
    if parts:   # "All sites": each sensor is checked on its own, as it was analysed
        calc, dq_checks, findings, infos, ts_k = [], [], [], [], []
        for label, ts_b, v_b, r_b in parts:
            c_b, dq_b, f_b, info_b, ts_b_k = _checks(ts_b, v_b, r_b, ext, chg, weights, units)
            calc += [replace(c, name=f"{label}: {c.name}") for c in c_b]
            dq_checks += [replace(c, name=f"{label}: {c.name}") for c in dq_b]
            findings += [replace(f, title=f"{label}: {f.title}") for f in f_b]
            infos.append(info_b)
            ts_k += list(ts_b_k)
        info = _merge_info(infos)
    else:
        calc, dq_checks, findings, info, ts_k = _checks(timestamps, values, result, ext, chg, weights, units)
    calc_ok = all(c.ok for c in calc)
    data_ok = not any(f.priority == "High" for f in findings)
    order = {"High": 0, "Medium": 1, "Low": 2}
    findings.sort(key=lambda f: order[f.priority])

    t = pd.to_datetime(pd.Series(ts_k), errors="coerce")
    start, end = (_fmt_t(t.min()), _fmt_t(t.max())) if t.notna().any() else ("", "")
    loc = location or value_column
    u = f" ({units})" if units else ""

    B = Builder()
    B.p("Titanium Analytics", size=11, color=MUTED)
    title = B.doc.add_paragraph()
    _run(title, "Due Diligence Report", bold=True, size=20)
    sub = B.p(f"{loc}{u}  |  {start} to {end}", size=11, color=MUTED)
    _bottom_rule(sub)
    B.footer(f"Due diligence  |  {loc}, {start} to {end}")

    # conclusion first
    B.h1("Conclusion")
    if calc_ok:
        B.p("Every value the analysis produced was recalculated independently from the readings and matches.",
            bold_lead="The calculations are correct. ")
    else:
        bad = [c.name for c in calc if not c.ok]
        B.p("Differences were found in: " + ", ".join(bad) + ". See section 2.", bold_lead="Some calculations differ. ")
    if data_ok and calc_ok:
        B.p("No high-priority data or method issues were found.", bold_lead="The results can be used as they are. ")
    elif data_ok:
        B.p("No high-priority data or method issues were found; the calculation differences above must be explained first.",
            bold_lead="Data and method: ")
    else:
        B.p("; ".join(f.title for f in findings if f.priority == "High") + ".", bold_lead="But the results need care: ")
    B.table(["Area", "Verdict"], [
        ["Calculations", "Correct - 0 differences" if calc_ok else "Differences found"],
        ["Data quality", "No issues" if not any(f.priority in ("High", "Medium") and "AI report" not in f.title for f in findings)
         else "Issues found - see section 3"],
        ["Method fit", "Hour-of-day parts of the AI report do not apply (daily data)" if info["daily"] else "Suitable"],
    ], [2.0, 4.5], first_col_bold=True)

    B.h1("1. What was reviewed")
    s = result.summary or {}
    B.kv([["Source", source_name or "Current analysis"],
          ["Series", value_column],
          ["Period", f"{start} to {end}"],
          ["Readings", f"{len(table):,} used of {int(s.get('readings_in_file', len(values))):,} in the file; {info['resolution']}"],
          ["Settings", f"{ext.baseline_method}, Window {ext.window}, K_E {ext.k_e}, K_P {ext.k_p}, N_P {ext.n_p}, N_M {ext.n_m}, "
                       f"K_M {ext.k_m}, N_exit {ext.n_exit}; ROC window {chg.roc_window}, baseline {chg.roc_baseline_window}, "
                       f"ROC_K {chg.roc_k}, frequency {chg.frequency_window}/{chg.frequency_min_count}; Max time gap {ext.max_gap_minutes:g} min"],
          ["Method", "Each statistic was recalculated with separate code written from the framework rules (not by calling the "
                     "analysis engine) and compared value by value with the engine's results."]])

    B.h1("2. Calculation checks")
    t2 = B.table(["Area", "Check", "Detail", "Result"],
                 [[c.area, c.name, c.detail + (f" - {c.note}" if c.note and not c.ok else ""), _result_cell(c)[0]] for c in calc],
                 [1.1, 2.3, 2.3, 0.8])
    for row, c in zip(t2.rows[1:], calc):
        _shade(row.cells[3], _result_cell(c)[1])

    B.h1("3. Data quality and method checks")
    t3 = B.table(["Area", "Check", "Detail", "Result"],
                 [[c.area, c.name, c.detail, _result_cell(c)[0]] for c in dq_checks], [1.1, 2.3, 2.3, 0.8])
    for row, c in zip(t3.rows[1:], dq_checks):
        _shade(row.cells[3], _result_cell(c)[1])

    B.h1("4. Findings")
    if not findings:
        B.p("No findings.")
    for i, f in enumerate(findings, 1):
        B.h2(f"4.{i} {f.title} ({f.priority})")
        for ln in f.lines:
            B.bullet(ln)
    if chart_png:
        B.image(chart_png, 6.2, "Analysis chart: readings, normal range and flagged readings.")

    B.h1("5. Recommendations")
    recs = []
    if info["zero_runs"]:
        recs.append(["High", "Treat the zero runs as missing data: check the meter / export, exclude them, and run the analysis again "
                             "(for example on the periods before and after)."])
    if info["daily"]:
        recs.append(["High", "For daily data use the statistical report and the monthly figures; read the AI report's hour-of-day "
                             "and Day/Night parts as not applicable."])
    if any("Lower limit" in f.title for f in findings):
        recs.append(["Medium", "Read lower limits below zero as zero; consider the MAD or percentile method for consumption data."])
    if any("gap" in f.title for f in findings):
        recs.append(["Medium", "Check the time gaps; set Max time gap if readings after a gap should not join the baseline."])
    if any("Z-score undefined" in f.title for f in findings):
        recs.append(["Medium", "Ignore Z-scores and Extreme flags on flat readings; the analysis engine should treat a near-zero spread as zero (Z undefined)."])
    if any("Flat" in f.title for f in findings):
        recs.append(["Medium", "Check the sensor for the flat periods."])
    if not calc_ok:
        recs.insert(0, ["High", "Do not use these results until the calculation differences are explained."])
    recs.append(["Low", "Run the same data with a second Window setting before relying on a single Confirmed/Materialized Shift count."])
    tr = B.table(["Priority", "Action"], recs, [0.9, 5.6])
    for row, r in zip(tr.rows[1:], recs):
        _shade(row.cells[0], PRIORITY_FILL[r[0]])

    B.h1("6. Final conclusion")
    if calc_ok and data_ok:
        conclusion = ("The analysis is calculated correctly and no high-priority data or method issues were found. "
                      "The results can be used as reported.")
    elif calc_ok:
        conclusion = ("The analysis is calculated correctly: every number traces back to the readings through the documented rules. "
                      "The results should be read with the high-priority findings above in mind before they are used for decisions or customer reports.")
    else:
        conclusion = "Calculation differences were found. Investigate them before using these results."
    B.p(conclusion)
    B.p(f"Generated {(generated or datetime.now()).strftime('%Y-%m-%d %H:%M')} by the Extreme & Change Analytics Lab "
        "(due diligence: independent recalculation and data checks).", size=9, color=MUTED, italic=True)

    summary = {"calculations_ok": calc_ok, "data_ok": data_ok, "checks": len(calc) + len(dq_checks),
               "differences": sum(not c.ok for c in calc), "findings": len(findings),
               "high_findings": sum(f.priority == "High" for f in findings),
               "findings_list": [{"priority": f.priority, "title": f.title} for f in findings],
               "conclusion": conclusion}
    return B.bytes(), summary
