"""
extreme_change_engine.py

Implements the Consolidated Standardized Time-Series Analytics Framework:
  - Channel 1 (Extreme):    is the value outside its normal range?
  - Channel 2 (Change):     is the series' rate of movement abnormal?
  - Persistence/Hysteresis: how long has a deviation sustained?
  - Materiality:            is the deviation significant enough to report?

Six interchangeable baseline methods are supported for the Extreme
channel (selectable per run): rolling Bollinger/Z-score, EWMA, percentile/
quantile, IQR fences, MAD/robust Z-score, and the same-time (schedule-aware)
baseline, which compares each reading with the same weekday and time of day
in the previous weeks so regular start-ups and setbacks are not flagged. The Change channel always
uses its own standardized Rate-of-Change (Z_ROC) baseline, independent of
whichever Extreme method is selected, per the framework's requirement
that the two channels stay analytically separate.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import math
import warnings
import pandas as pd
import numpy as np


# --------------------------------------------------------------------------
# Parameters
# --------------------------------------------------------------------------

@dataclass
class ExtremeParams:
    baseline_method: str = "bollinger"   # bollinger | ewma | percentile | iqr | mad | sametime
    window: int = 20                     # W: rolling lookback for MA/sigma
    ewma_alpha: float = 0.3              # alpha for EWMA baseline
    k_e: float = 2.0                     # extreme entry threshold (std devs)
    k_p: float = 1.0                     # persistence continuation threshold (< k_e)
    n_p: int = 3                         # min consecutive periods for "Persistent"
    n_m: int = 7                         # min consecutive periods for "Confirmed/Materialized"
    k_m: float = 1.2                     # min mean |Z| over the event for confirmed shift
    n_exit: int = 1                      # consecutive sub-threshold periods to close an event
    percentile_p: float = 0.01           # p for percentile method (uses p and 1-p)
    k_iqr: float = 1.5                   # IQR fence multiplier
    max_gap_minutes: float = 30.0        # remove a reading that comes longer than this after the previous one (0 = off)
    same_time_weeks: int = 4             # sametime: previous weeks compared (same weekday and time of day)
    same_time_spread_days: float = 7.0   # sametime: days of residuals used for the spread


@dataclass
class ChangeParams:
    roc_window: int = 1                  # h: horizon for ROC(t,h)
    roc_baseline_window: int = 20        # rolling window for ROC's own mean/std
    roc_k: float = 2.0                   # |Z_ROC| threshold for abnormal change
    frequency_window: int = 10           # trailing periods to count recurrence
    frequency_min_count: int = 2         # min abnormal changes in window to be "material"


@dataclass
class MaterialityWeights:
    w_magnitude: float = 0.4
    w_duration: float = 0.4
    w_frequency: float = 0.2


# --------------------------------------------------------------------------
# Extreme channel
# --------------------------------------------------------------------------

def _rolling_mad(series: pd.Series, window: int) -> pd.Series:
    def mad(x):
        med = np.median(x)
        return np.median(np.abs(x - med))
    return series.rolling(window, min_periods=2).apply(mad, raw=True)


SAME_TIME_MIN_REFS = 2      # at least 2 of the previous weeks must have a reading at that time
MAD_TO_SD = 1.4826          # median absolute deviation -> standard deviation (normal data)


def same_time_parts(timestamps, values, weeks: int = 4, spread_days: float = 7.0):
    """Same-time (schedule-aware) baseline.

    centre  = median of the readings at the same weekday and time of day in each of
              the previous `weeks` weeks (the reading nearest to t - k weeks, within
              half the normal reading interval); needs SAME_TIME_MIN_REFS of them.
    spread  = 1.4826 x the median |reading - centre| over the last `spread_days`
              days (time window, right-closed, including the reading itself);
              needs one day of residuals (at least 3).
    Returns (centre, spread, step_minutes) as numpy arrays in the input order."""
    t = pd.to_datetime(pd.Series(list(timestamps)), errors="coerce")
    if getattr(t.dt, "tz", None) is not None:
        t = t.dt.tz_localize(None)
    if t.isna().all() or pd.api.types.is_numeric_dtype(pd.Series(list(timestamps))):
        raise ValueError("The same-time baseline needs a time column.")
    v = np.asarray(values, float)
    n = len(v)
    order = np.argsort(t.to_numpy("datetime64[ns]"), kind="stable")
    ts = t.to_numpy("datetime64[ns]")[order]
    vs = v[order]
    d = np.diff(ts).astype("timedelta64[s]").astype(float) / 60.0
    d = d[np.isfinite(d) & (d > 0)]
    step = float(np.median(d)) if len(d) else 1440.0
    tol = pd.Timedelta(minutes=max(step / 2.0, 0.5))
    ok = ~pd.isna(ts) & np.isfinite(vs)
    ref = pd.DataFrame({"t": ts[ok], "rv": vs[ok]})
    refs = np.full((n, max(int(weeks), 1)), np.nan)
    for k in range(1, max(int(weeks), 1) + 1):
        q = pd.DataFrame({"t": ts - np.timedelta64(7 * k, "D"), "i": np.arange(n)})
        q = q[~pd.isna(q["t"])]
        m = pd.merge_asof(q.sort_values("t"), ref, on="t", direction="nearest", tolerance=tol)
        refs[m["i"].to_numpy(), k - 1] = m["rv"].to_numpy(float)
    cnt = np.isfinite(refs).sum(axis=1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)       # all-NaN rows -> NaN
        centre_s = np.where(cnt >= SAME_TIME_MIN_REFS, np.nanmedian(refs, axis=1), np.nan)
    resid = np.abs(vs - centre_s)
    per_day = 1440.0 / step if step > 0 else 1.0
    minp = int(max(3, round(per_day)))
    spread_s = np.full(n, np.nan)
    good = ~pd.isna(ts)
    rs = pd.Series(resid[good], index=pd.DatetimeIndex(ts[good]))
    spread_s[good] = rs.rolling(pd.Timedelta(days=spread_days), min_periods=minp).median().to_numpy(float)
    spread_s = MAD_TO_SD * spread_s
    centre = np.empty(n); spread = np.empty(n)
    centre[order] = centre_s; spread[order] = spread_s
    return centre, spread, step


def compute_baseline(x: pd.Series, params: ExtremeParams):
    """Returns (ma, sigma, upper_limit, lower_limit, z) for the chosen method.
    For percentile/IQR methods, z is a magnitude-comparable pseudo-Z
    (computed from the overall mean/std) since those methods define limits
    directly rather than via a Z threshold; the extreme decision for those
    methods still uses the direct upper/lower limits, not z."""
    method = params.baseline_method

    if method == "bollinger":
        ma = x.rolling(params.window, min_periods=2).mean()
        sigma = x.rolling(params.window, min_periods=2).std(ddof=1)
        upper = ma + params.k_e * sigma
        lower = ma - params.k_e * sigma
        z = (x - ma) / sigma
        return ma, sigma, upper, lower, z

    if method == "ewma":
        ma = x.ewm(alpha=params.ewma_alpha, adjust=False).mean()
        sigma = x.rolling(params.window, min_periods=2).std(ddof=1)
        upper = ma + params.k_e * sigma
        lower = ma - params.k_e * sigma
        z = (x - ma) / sigma
        return ma, sigma, upper, lower, z

    if method == "mad":
        med = x.expanding(min_periods=2).median()
        mad = _rolling_mad(x, params.window)
        mad_safe = mad.replace(0, np.nan)
        robust_z = 0.6745 * (x - med) / mad_safe
        upper = med + (params.k_e / 0.6745) * mad_safe
        lower = med - (params.k_e / 0.6745) * mad_safe
        return med, mad, upper, lower, robust_z

    if method == "percentile":
        lower_q = x.quantile(params.percentile_p)
        upper_q = x.quantile(1 - params.percentile_p)
        overall_mean = x.mean()
        overall_std = x.std(ddof=1)
        z = (x - overall_mean) / overall_std if overall_std else x * 0
        upper = pd.Series(upper_q, index=x.index)
        lower = pd.Series(lower_q, index=x.index)
        ma = pd.Series(overall_mean, index=x.index)
        return ma, pd.Series(overall_std, index=x.index), upper, lower, z

    if method == "iqr":
        q1 = x.quantile(0.25)
        q3 = x.quantile(0.75)
        iqr = q3 - q1
        upper = pd.Series(q3 + params.k_iqr * iqr, index=x.index)
        lower = pd.Series(q1 - params.k_iqr * iqr, index=x.index)
        overall_mean = x.mean()
        overall_std = x.std(ddof=1)
        z = (x - overall_mean) / overall_std if overall_std else x * 0
        return pd.Series(overall_mean, index=x.index), pd.Series(overall_std, index=x.index), upper, lower, z

    if method == "sametime":
        centre, spread, _ = same_time_parts(x.index, x.to_numpy(float),
                                            params.same_time_weeks, params.same_time_spread_days)
        ma = pd.Series(centre, index=x.index)
        sigma = pd.Series(spread, index=x.index)
        safe = sigma.replace(0, np.nan)
        z = (x - ma) / safe
        upper = ma + params.k_e * safe
        lower = ma - params.k_e * safe
        return ma, sigma, upper, lower, z

    raise ValueError(f"Unknown baseline_method: {method}")


def extreme_channel(x: pd.Series, params: ExtremeParams) -> pd.DataFrame:
    ma, sigma, upper, lower, z = compute_baseline(x, params)

    if params.baseline_method in ("percentile", "iqr"):
        extreme_flag = (x > upper) | (x < lower)
    else:
        extreme_flag = z.abs() >= params.k_e

    direction = np.where(x > upper, "upper", np.where(x < lower, "lower", "none"))
    delta_upper = x - upper
    delta_lower = lower - x
    delta_upper_pct = np.where(upper != 0, delta_upper / upper * 100, np.nan)
    delta_lower_pct = np.where(lower != 0, delta_lower / lower * 100, np.nan)

    return pd.DataFrame({
        "MovingAverage": ma,
        "RollingStdDev": sigma,
        "UpperLimit": upper,
        "LowerLimit": lower,
        "ZScore": z,
        "ExtremeFlag": extreme_flag,
        "ExtremeDirection": direction,
        "DeltaUpper": delta_upper,
        "DeltaLower": delta_lower,
        "DeltaUpper_pct": delta_upper_pct,
        "DeltaLower_pct": delta_lower_pct,
    }, index=x.index)


# --------------------------------------------------------------------------
# Persistence / hysteresis state machine
# --------------------------------------------------------------------------

def persistence_state_machine(z: pd.Series, extreme_flag: pd.Series, params: ExtremeParams) -> pd.DataFrame:
    """Implements hysteresis: a stronger threshold (k_e) starts an event, a
    weaker threshold (k_p) maintains it, and n_exit consecutive periods
    below k_p closes it. Promotes to 'Persistent' at n_p periods and to
    'Confirmed/Materialized Shift' at n_m periods with mean |Z| >= k_m."""
    n = len(z)
    states = [""] * n
    persistence_counts = [0] * n
    event_starts = [None] * n
    event_ends = [None] * n
    mean_z_event = [np.nan] * n

    in_event = False
    persistence = 0
    event_zs: list[float] = []
    exit_streak = 0
    event_start_idx = None
    # running sum / count of the finite |Z| in the event (= np.nanmean(np.abs(event_zs)),
    # without re-adding the whole event at every reading)
    abs_sum, abs_n = 0.0, 0

    z_vals = z.to_numpy()
    trigger = extreme_flag.to_numpy()
    idx = z.index
    idx_list = list(idx)            # plain list: fast lookups inside the loop

    def _add(v):
        nonlocal abs_sum, abs_n
        if not math.isnan(v):
            abs_sum += abs(v); abs_n += 1

    def _mean():
        return abs_sum / abs_n if abs_n else np.nan

    for i in range(n):
        zi = z_vals[i]
        continuation = (not math.isnan(zi)) and abs(zi) >= params.k_p
        triggers_now = bool(trigger[i])

        if not in_event:
            if triggers_now:
                in_event = True
                persistence = 1
                event_zs = [zi]
                abs_sum, abs_n = 0.0, 0
                _add(zi)
                event_start_idx = i
                exit_streak = 0
                states[i] = "Extreme triggered"
            else:
                persistence = 0
                states[i] = "Normal"
        else:
            if continuation:
                exit_streak = 0
                persistence += 1
                event_zs.append(zi)
                _add(zi)
                mean_abs_z = _mean()
                if persistence >= params.n_m and mean_abs_z >= params.k_m:
                    states[i] = "Confirmed/Materialized Shift"
                elif persistence >= params.n_p:
                    states[i] = "Persistent"
                else:
                    states[i] = "Extreme/elevated"
            else:
                exit_streak += 1
                if exit_streak >= params.n_exit:
                    states[i] = "Persistence ends"
                    event_ends[event_start_idx] = idx_list[i]
                    in_event = False
                    persistence = 0
                    event_zs = []
                    abs_sum, abs_n = 0.0, 0
                    event_start_idx = None
                else:
                    # still within tolerance, treat as still-persistent (noise tolerance)
                    persistence += 1
                    event_zs.append(zi)
                    _add(zi)
                    states[i] = "Persistent" if persistence >= params.n_p else "Extreme/elevated"

        persistence_counts[i] = persistence
        if event_start_idx is not None:
            event_starts[i] = idx_list[event_start_idx]
            mean_z_event[i] = _mean() if event_zs else np.nan

    return pd.DataFrame({
        "State": states,
        "PersistenceCount": persistence_counts,
        "EventStartTime": event_starts,
        "EventEndTime": event_ends,
        "MeanZ_event": mean_z_event,
    }, index=idx)


# --------------------------------------------------------------------------
# Change / Rate-of-Change channel
# --------------------------------------------------------------------------

def change_channel(x: pd.Series, params: ChangeParams) -> pd.DataFrame:
    delta_x = x.diff(1)
    roc = (x - x.shift(params.roc_window)) / params.roc_window
    roc_mean = roc.rolling(params.roc_baseline_window, min_periods=2).mean()
    roc_sigma = roc.rolling(params.roc_baseline_window, min_periods=2).std(ddof=1)
    z_roc = (roc - roc_mean) / roc_sigma

    abnormal_change = z_roc.abs() >= params.roc_k
    frequency_count = abnormal_change.rolling(params.frequency_window, min_periods=1).sum()
    material_change = abnormal_change & (frequency_count >= params.frequency_min_count)

    return pd.DataFrame({
        "DeltaX": delta_x,
        "ROC": roc,
        "ROC_MeanBaseline": roc_mean,
        "ROC_StdDev": roc_sigma,
        "ROC_ZScore": z_roc,
        "AbnormalChangeFlag": abnormal_change.fillna(False),
        "FrequencyCount": frequency_count,
        "MaterialChangeFlag": material_change.fillna(False),
    }, index=x.index)


# --------------------------------------------------------------------------
# Materiality
# --------------------------------------------------------------------------

def materiality(extreme_df: pd.DataFrame, persistence_df: pd.DataFrame,
                 change_df: pd.DataFrame, ext_params: ExtremeParams,
                 weights: MaterialityWeights) -> pd.DataFrame:
    magnitude_criterion = extreme_df["ExtremeFlag"]
    duration_criterion = persistence_df["PersistenceCount"] >= ext_params.n_p
    material_extreme = magnitude_criterion & duration_criterion
    confirmed_shift = persistence_df["State"] == "Confirmed/Materialized Shift"

    z = extreme_df["ZScore"].abs()
    magnitude_score = (z / ext_params.k_e).clip(upper=3) / 3
    duration_score = (persistence_df["PersistenceCount"] / ext_params.n_m).clip(upper=1)
    frequency_score = (change_df["FrequencyCount"] / max(ext_params.n_m, 1)).clip(upper=1)

    materiality_score = (
        weights.w_magnitude * magnitude_score.fillna(0)
        + weights.w_duration * duration_score.fillna(0)
        + weights.w_frequency * frequency_score.fillna(0)
    )

    return pd.DataFrame({
        "MaterialExtremeFlag": material_extreme,
        "ConfirmedShiftFlag": confirmed_shift,
        "MaterialChangeFlag": change_df["MaterialChangeFlag"],
        "MaterialityScore": materiality_score.round(4),
    }, index=extreme_df.index)


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

def time_gaps(index, max_gap_minutes: float):
    """Minutes since the previous reading (as in the file), and True for every
    reading whose gap is longer than max_gap_minutes - those readings are
    skipped (removed). Each reading is checked against the reading just before it in the file.
    Off when max_gap_minutes <= 0, when there is no time column, or when the
    normal reading interval is already that long (hourly / daily data)."""
    gap_min = pd.Series(np.nan, index=index, dtype="float64")
    skip = pd.Series(False, index=index)
    no_time = "Max time gap not applied: no time column."
    if len(index) == 0 or pd.api.types.is_numeric_dtype(index):
        return gap_min, skip, no_time
    try:
        t = pd.to_datetime(pd.Series(index), errors="coerce")
    except (TypeError, ValueError):
        return gap_min, skip, no_time
    if t.isna().all():
        return gap_min, skip, no_time
    step = t.diff().dt.total_seconds().div(60).to_numpy()
    gap_min = pd.Series(step, index=index, dtype="float64")
    if not max_gap_minutes or max_gap_minutes <= 0:
        return gap_min, skip, "Max time gap is off."
    typical = float(np.nanmedian(step)) if np.isfinite(step).any() else 0.0
    if typical >= max_gap_minutes:
        return gap_min, skip, (f"Max time gap not applied: readings are normally {typical:g} min apart, "
                               f"which is not shorter than {max_gap_minutes:g} min.")
    skip = pd.Series(np.nan_to_num(step, nan=0.0) > max_gap_minutes, index=index)
    return gap_min, skip, ""


@dataclass
class AnalysisResult:
    table: pd.DataFrame
    summary: dict = field(default_factory=dict)
    keep: np.ndarray | None = None          # False = removed by Max time gap (positions in the input)
    gap_minutes: np.ndarray | None = None   # minutes since the previous reading in the file


# ------------------------------------------------------------------ result cache
# The reports, due diligence, evaluation and trends all re-run the same analysis
# with the same data and settings. The last few results are kept in memory, keyed
# by a fingerprint of the readings and every setting; callers get their own copy.
import copy as _copy
import hashlib as _hashlib
import threading as _threading
from collections import OrderedDict as _OrderedDict

_RESULT_CACHE: "_OrderedDict[str, AnalysisResult]" = _OrderedDict()
_RESULT_LOCK = _threading.Lock()
RESULT_CACHE_SIZE = 6


def _fingerprint(timestamps, values, ext_params, chg_params, weights, gap_times) -> str:
    h = _hashlib.sha1()
    for part in (timestamps, values, gap_times):
        if part is None:
            h.update(b"none|")
            continue
        try:
            arr = np.asarray(pd.Index(part).astype("int64") if pd.api.types.is_datetime64_any_dtype(pd.Index(part))
                             else pd.Index(part).astype(str) if pd.Index(part).dtype == object else part)
            h.update(np.ascontiguousarray(arr).tobytes() if arr.dtype != object else "|".join(map(str, arr)).encode())
        except Exception:  # noqa: BLE001 - unusual input: fingerprint the text
            h.update("|".join(map(str, list(part))).encode())
        h.update(f"|{len(part)}|".encode())
    h.update(repr((ext_params, chg_params, weights)).encode())
    return h.hexdigest()


def _copy_result(r: AnalysisResult) -> AnalysisResult:
    return AnalysisResult(table=r.table.copy(), summary=_copy.deepcopy(r.summary),
                          keep=None if r.keep is None else r.keep.copy(),
                          gap_minutes=None if r.gap_minutes is None else np.array(r.gap_minutes, copy=True))


def clear_result_cache() -> None:
    with _RESULT_LOCK:
        _RESULT_CACHE.clear()


def run_analysis(timestamps, values, ext_params: ExtremeParams,
                  chg_params: ChangeParams, weights: MaterialityWeights, gap_times=None) -> AnalysisResult:
    """gap_times (optional): the true UTC time of each reading (e.g. from a
    "Timestamp (UTC)" column). Gaps are then measured on it, so a daylight-saving
    clock change in the local time is never mistaken for a gap.
    Results are cached (same readings + same settings -> same result)."""
    try:
        key = _fingerprint(timestamps, values, ext_params, chg_params, weights, gap_times)
    except Exception:  # noqa: BLE001
        key = None
    if key is not None:
        with _RESULT_LOCK:
            hit = _RESULT_CACHE.get(key)
            if hit is not None:
                _RESULT_CACHE.move_to_end(key)
                return _copy_result(hit)
    res = _run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times)
    if key is not None:
        with _RESULT_LOCK:
            _RESULT_CACHE[key] = _copy_result(res)
            while len(_RESULT_CACHE) > RESULT_CACHE_SIZE:
                _RESULT_CACHE.popitem(last=False)
    return res


def _run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=None) -> AnalysisResult:
    x = pd.Series(values, index=pd.Index(timestamps, name="Timestamp"), dtype="float64")

    # readings that come too long after the previous one are removed: they are
    # not in any calculation and not in the results
    gap_index = x.index
    if gap_times is not None and len(gap_times) == len(x):
        gap_index = pd.DatetimeIndex(pd.to_datetime(list(gap_times), utc=True)).tz_localize(None)
    gap_min, skip, gap_note = time_gaps(gap_index, ext_params.max_gap_minutes)
    keep = ~skip.to_numpy()
    xk = x[keep]

    extreme_df = extreme_channel(xk, ext_params)
    persistence_df = persistence_state_machine(extreme_df["ZScore"], extreme_df["ExtremeFlag"], ext_params)
    change_df = change_channel(xk, chg_params)
    material_df = materiality(extreme_df, persistence_df, change_df, ext_params, weights)

    table = pd.concat([xk.rename("Value"), extreme_df, persistence_df, change_df, material_df], axis=1)
    table["TimeGap_min"] = gap_min.round(2).to_numpy()[keep]
    table.reset_index(inplace=True)

    summary = {
        "row_count": int(len(table)),
        "readings_in_file": int(len(x)),
        "baseline_method": ext_params.baseline_method,
        "extreme_periods": int(extreme_df["ExtremeFlag"].sum()),
        "persistent_periods": int((persistence_df["State"] == "Persistent").sum()),
        "confirmed_shift_periods": int((persistence_df["State"] == "Confirmed/Materialized Shift").sum()),
        "material_extreme_periods": int(material_df["MaterialExtremeFlag"].sum()),
        "abnormal_change_periods": int(change_df["AbnormalChangeFlag"].sum()),
        "material_change_periods": int(material_df["MaterialChangeFlag"].sum()),
        "max_gap_minutes": float(ext_params.max_gap_minutes),
        "skipped_readings": int(skip.sum()),
        "max_gap_note": gap_note,
        "max_abs_zscore": float(np.nanmax(np.abs(extreme_df["ZScore"]))) if len(extreme_df) else None,
    }
    return AnalysisResult(table=table, summary=summary, keep=keep, gap_minutes=gap_min.to_numpy())


# ------------------------------------------------------------------ several sites in one request
def run_grouped_analysis(timestamps, values, groups, ext_params: ExtremeParams, chg_params: ChangeParams,
                         weights: MaterialityWeights, gap_times=None) -> AnalysisResult:
    """"All sites": the readings come group by group (one block per site / sensor, see
    data_loader.extract_series). Each block is analysed on its own - its own baseline,
    limits, persistence and time gaps - and the results are joined in the same order,
    so readings of one site are never compared with another site's."""
    groups = list(groups or [])
    n = len(values)
    if len(groups) != n or len(set(groups)) < 2:
        return run_analysis(timestamps, values, ext_params, chg_params, weights, gap_times=gap_times)
    blocks, start = [], 0
    for i in range(1, n + 1):
        if i == n or groups[i] != groups[start]:
            blocks.append((start, i))
            start = i
    tables, keeps, gaps, sums = [], [], [], []
    ts, vs = list(timestamps), list(values)
    gt = list(gap_times) if gap_times is not None and len(gap_times) == n else None
    for a, b in blocks:
        if b - a < 5:
            raise ValueError(f"'{groups[a]}' has only {b - a} readings - at least 5 are needed for each site.")
        r = run_analysis(ts[a:b], vs[a:b], ext_params, chg_params, weights, gap_times=gt[a:b] if gt else None)
        tables.append(r.table)
        keeps.append(r.keep if r.keep is not None else np.ones(b - a, dtype=bool))
        gaps.append(r.gap_minutes if r.gap_minutes is not None else np.full(b - a, np.nan))
        sums.append(r.summary)
    table = pd.concat(tables, ignore_index=True)
    add = ("row_count", "readings_in_file", "extreme_periods", "persistent_periods", "confirmed_shift_periods",
           "material_extreme_periods", "abnormal_change_periods", "material_change_periods", "skipped_readings")
    summary = dict(sums[0])
    for k in add:
        summary[k] = int(sum(int(s.get(k) or 0) for s in sums))
    zs = [s.get("max_abs_zscore") for s in sums if s.get("max_abs_zscore") is not None]
    summary["max_abs_zscore"] = float(max(zs)) if zs else None
    notes = [f"{groups[a]}: {s['max_gap_note']}" for (a, _), s in zip(blocks, sums) if s.get("max_gap_note")]
    summary["max_gap_note"] = " | ".join(notes) if notes else sums[0].get("max_gap_note")
    summary["groups"] = [{"group": groups[a], "readings": b - a, "row_count": s["row_count"],
                          "extreme_periods": s["extreme_periods"], "summary": dict(s)} for (a, b), s in zip(blocks, sums)]
    return AnalysisResult(table=table, summary=summary, keep=np.concatenate(keeps), gap_minutes=np.concatenate(gaps))


def split_by_group(timestamps, values, result: AnalysisResult) -> list:
    """The parts of an "All sites" result, one per site / sensor: [(label, timestamps, values, result)].
    [] when the result holds one series. Used by the due diligence and the evaluation, which check
    and score each sensor on its own (as it was analysed)."""
    groups = (result.summary or {}).get("groups") or []
    n, rows = len(values), len(result.table)
    if len(groups) < 2 or sum(int(g.get("readings") or 0) for g in groups) != n \
            or sum(int(g.get("row_count") or 0) for g in groups) != rows:
        return []
    series = (result.summary or {}).get("series") or []
    ts, vs = list(timestamps), list(values)
    parts, a, r0 = [], 0, 0
    for k, g in enumerate(groups):
        b, r1 = a + int(g["readings"]), r0 + int(g["row_count"])
        sid = str((series[k] if k < len(series) else {}).get("sensor_id") or "")
        label = g["group"] + (f" · SensorID {sid}" if sid and not sid.endswith("IDs") else "")
        sub = AnalysisResult(table=result.table.iloc[r0:r1].reset_index(drop=True),
                             summary=dict(g.get("summary") or {}),
                             keep=None if result.keep is None else np.asarray(result.keep)[a:b],
                             gap_minutes=None if result.gap_minutes is None else np.asarray(result.gap_minutes)[a:b])
        parts.append((label, ts[a:b], vs[a:b], sub))
        a, r0 = b, r1
    return parts
