"""
trend_insights.py - trends, a simple next-day forecast and early-warning
signals, calculated (no machine learning) so the AI can explain them.

compute_insights(df, units) -> dict (JSON-safe)

  monthly     one row per month: average, daytime / night average (sub-daily
              data), daily swing, up/down swings per day, large jumps per day,
              stuck and missing hours, Extreme share (engine) and share flagged
              by the same-time comparison
  same_time   each reading compared with the same weekday and time over the
              previous 4 weeks (the regular schedule is then normal)
  forecast    next-day expected value and range, from the method with the
              smaller error over the last 28 days ("same time yesterday" or
              "same weekday and time, last 4 weeks"); readings of the last
              7 days outside the range are early warnings
  signals     plain-English findings with priority: year-on-year changes,
              rising oscillation or daily swing, stuck / missing data, early
              warnings, schedule-driven flags, and equipment-health trends
  health      equipment health (equipment_health.py): morning recovery time,
              significant cycles per day, Mann-Kendall / Theil-Sen trend tests
              of the health measures with a projection for worsening ones

df needs Timestamp and Value; ExtremeFlag and State are used when present.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

DAY_HOURS = range(12, 18)                 # "daytime" = 12:00-17:59
NIGHT_HOURS = (23, 0, 1, 2, 3, 4, 5, 6)   # "night" = 23:00-06:59


def _r(x, n=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if not math.isfinite(x) else round(x, n)


def _fmt(v, u=""):
    if v is None:
        return "-"
    return (f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.2f}".rstrip("0").rstrip(".")) + u


def _bool(s):
    return s.astype(str).str.lower().isin(["true", "1", "yes"]) if s.dtype == object else s.fillna(False).astype(bool)


# ------------------------------------------------------------------ helpers
def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    d = pd.DataFrame({"ts": pd.to_datetime(df["Timestamp"], errors="coerce"),
                      "v": pd.to_numeric(df["Value"], errors="coerce")})
    if "ExtremeFlag" in df:
        d["ext"] = _bool(df["ExtremeFlag"]).to_numpy()
    if "State" in df:
        d["state"] = df["State"].astype(str).to_numpy()
    d = d.dropna(subset=["ts", "v"]).sort_values("ts").reset_index(drop=True)
    return d


def _interval_minutes(d) -> float:
    step = d.ts.diff().dt.total_seconds().div(60)
    step = step[step > 0]
    return float(step.median()) if len(step) else float("nan")


def _runs(mask: np.ndarray, min_len: int):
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


# ------------------------------------------------------------ same-time baseline
def same_time(d: pd.DataFrame, interval: float, daily: bool) -> pd.DataFrame:
    """Expected value = median of the same weekday and time over the previous
    4 weeks; z = residual / robust spread of that slot's past residuals."""
    if daily:
        slot = d.ts.dt.dayofweek
    else:
        step = max(1, int(round(interval)))
        mins = (d.ts.dt.hour * 60 + d.ts.dt.minute + d.ts.dt.second / 60)
        slot = d.ts.dt.dayofweek * 1440 + (np.round(mins / step) * step).astype(int) % 1440
    g = d.assign(slot=slot.to_numpy())
    exp = g.groupby("slot")["v"].transform(lambda s: s.shift(1).rolling(4, min_periods=2).median())
    res = g["v"] - exp
    spread = res.abs().groupby(g["slot"]).transform(lambda s: s.shift(1).rolling(8, min_periods=3).median()) * 1.4826
    nz = d.v.diff().abs()
    floor = float(nz[nz > 0].min()) if (nz > 0).any() else 0.0          # sensor resolution
    spread = spread.clip(lower=max(floor, 1e-9))
    z = res / spread
    return pd.DataFrame({"expected": exp, "res": res, "z": z, "flag": z.abs() >= 3})


# ------------------------------------------------------------------ forecast
def _lag_day(d: pd.DataFrame, interval: float) -> np.ndarray:
    """Value at the same time one day earlier (nearest reading within half an interval)."""
    tol = pd.Timedelta(minutes=max(interval / 2, 1))
    a = d[["ts"]].copy(); a["k"] = a.ts.astype("int64")
    b = pd.DataFrame({"k": (d.ts + pd.Timedelta(days=1)).astype("int64"), "lag": d.v})
    m = pd.merge_asof(a.sort_values("k"), b.sort_values("k"), on="k", direction="nearest",
                      tolerance=int(tol.value))
    return m.sort_index()["lag"].to_numpy(float)


def forecast(d: pd.DataFrame, st: pd.DataFrame, interval: float, daily: bool, units: str) -> dict:
    """Tested adaptive forecast (forecasting.py) for readings taken during the day with
    7+ weeks of history; otherwise the simple forecast below."""
    if not daily:
        try:
            from app.services.forecasting import forecast_v2
            v2 = forecast_v2(d, interval, units)
        except Exception:  # noqa: BLE001 - the simple forecast still works
            v2 = None
        if v2:
            return _with_warnings(d, v2, v2.pop("_pred_readings"), daily)
    return _simple_forecast(d, st, interval, daily, units)


def _with_warnings(d: pd.DataFrame, fc: dict, pred_all: np.ndarray, daily: bool) -> dict:
    """Early warnings: runs of readings outside the expected range in the last 7 days
    (one reading outside is normal noise; a run of 4 - 2 for daily data - is not)."""
    end = d.ts.max()
    band = fc["range_plus_minus"]
    v = d.v.to_numpy(float)
    last7 = (d.ts >= end - pd.Timedelta(days=7)).to_numpy()
    out = last7 & np.isfinite(pred_all) & (np.abs(v - pred_all) > band)
    min_run = 2 if daily else 4
    runs = _runs(out, min_run)
    warnings = []
    for a, b in runs[-5:]:
        k = a + int(np.argmax(np.abs(v[a:b + 1] - pred_all[a:b + 1])))
        warnings.append({"time": str(d.ts.iat[a])[:16], "until": str(d.ts.iat[b])[:16], "readings": int(b - a + 1),
                         "value": _r(v[k]), "expected": _r(pred_all[k]), "difference": _r(v[k] - pred_all[k])})
    fc.update({"outside_range_last_7_days": int(out.sum()), "readings_last_7_days": int(last7.sum()),
               "warning_runs": len(runs), "min_run": min_run, "run_rule": f"{min_run} or more readings in a row outside the range",
               "warnings": warnings})
    return fc


def _simple_forecast(d: pd.DataFrame, st: pd.DataFrame, interval: float, daily: bool, units: str) -> dict:
    end = d.ts.max()
    recent = d.ts >= end - pd.Timedelta(days=28)
    cand = {}
    if not daily:
        lag = _lag_day(d, interval)
        cand["same time yesterday"] = lag
    cand["same weekday and time, last 4 weeks"] = st["expected"].to_numpy(float)
    best, best_err, errs = None, None, {}
    for name, pred in cand.items():
        e = np.abs(d.v.to_numpy(float) - pred)[recent.to_numpy()]
        e = e[np.isfinite(e)]
        if len(e) >= 10:
            errs[name] = e
            if best is None or e.mean() < best_err.mean():
                best, best_err = name, e
    if best is None:
        return {"available": False, "reason": "Not enough history (needs at least two weeks)."}
    band = float(np.quantile(best_err, 0.98))       # 98% of the last 28 days fall inside
    pred_all = cand[best]
    # early warnings: runs of readings outside the range in the last 7 days
    # (one reading outside is normal noise; a run of 4 / 2 for daily data is not)
    last7 = (d.ts >= end - pd.Timedelta(days=7)).to_numpy()
    out = last7 & np.isfinite(pred_all) & (np.abs(d.v.to_numpy(float) - pred_all) > band)
    min_run = 2 if daily else 4
    runs = _runs(out, min_run)
    warnings = []
    for a, b in runs[-5:]:
        k = a + int(np.argmax(np.abs(d.v.to_numpy(float)[a:b + 1] - pred_all[a:b + 1])))
        warnings.append({"time": str(d.ts.iat[a])[:16], "until": str(d.ts.iat[b])[:16], "readings": int(b - a + 1),
                         "value": _r(d.v.iat[k]), "expected": _r(pred_all[k]), "difference": _r(d.v.iat[k] - pred_all[k])})
    # next-day (or next-7-days for daily data) expected values
    rows = []
    if daily:
        for k in range(1, 8):
            day = (end + pd.Timedelta(days=k)).normalize()
            same = d[(d.ts.dt.dayofweek == day.dayofweek) & (d.ts >= day - pd.Timedelta(days=28))].v
            c = float(same.median()) if len(same) else float(d.v.tail(7).median())
            rows.append({"time": day.strftime("%Y-%m-%d"), "expected": _r(c), "low": _r(c - band), "high": _r(c + band)})
    else:
        last_day = d[d.ts > end - pd.Timedelta(days=1)]
        hourly = last_day.groupby(last_day.ts.dt.hour).v.median()
        if best.startswith("same weekday"):
            nxt = (end + pd.Timedelta(days=1))
            ref = d[(d.ts.dt.dayofweek == nxt.dayofweek) & (d.ts >= end - pd.Timedelta(days=28))]
            hourly = ref.groupby(ref.ts.dt.hour).v.median()
        start = (end + pd.Timedelta(hours=1)).floor("h")
        for k in range(24):
            t = start + pd.Timedelta(hours=k)
            c = hourly.get(t.hour)
            if c is None or not math.isfinite(float(c)):
                continue
            rows.append({"time": t.strftime("%Y-%m-%d %H:00"), "expected": _r(c), "low": _r(c - band), "high": _r(c + band)})
    return {"available": True, "method": best, "typical_error": _r(best_err.mean()), "range_plus_minus": _r(band),
            "methods_error": {k: _r(v.mean()) for k, v in errs.items()},
            "outside_range_last_7_days": int(out.sum()), "readings_last_7_days": int(last7.sum()),
            "warning_runs": len(runs), "min_run": min_run, "run_rule": f"{min_run} or more readings in a row outside the range",
            "warnings": warnings, "next": rows, "units": units}


# ------------------------------------------------------------------ monthly
def monthly(d: pd.DataFrame, st: pd.DataFrame, interval: float, daily: bool) -> list[dict]:
    per_day = 1440 / interval if interval and interval > 0 else 1
    flat_min = max(6, int(round(per_day / 4)))
    same = np.r_[False, (d.v.to_numpy()[1:] == d.v.to_numpy()[:-1])]
    stuck = np.zeros(len(d), bool)
    for a, b in _runs(same, flat_min - 1):
        stuck[a - 1:b + 1] = True
    gap = d.ts.diff().dt.total_seconds().div(60).to_numpy()
    miss = np.where(np.nan_to_num(gap) > 3 * interval, (np.nan_to_num(gap) - interval) / 60, 0.0)
    diff = d.v.diff().to_numpy()
    nzd = np.abs(diff[np.isfinite(diff) & (diff != 0)])
    big_thr = float(np.quantile(nzd, 0.95)) if len(nzd) else float("inf")
    dd = d.assign(m=d.ts.dt.to_period("M"), day=d.ts.dt.normalize(), h=d.ts.dt.hour, stuck=stuck, miss=miss,
                  big=np.abs(np.nan_to_num(diff)) >= big_thr, stf=st["flag"].to_numpy())
    span_days = {}
    rows = []
    for m, g in dd.groupby("m"):
        ndays = g.day.nunique()
        sign = np.sign(g.v.diff().fillna(0).to_numpy()); sign = sign[sign != 0]
        rev = int(np.sum(sign[1:] != sign[:-1])) if len(sign) > 1 else 0
        full = ndays >= 0.6 * m.days_in_month
        row = {"month": m.strftime("%b %Y"), "key": str(m), "full": bool(full), "days": int(ndays),
               "readings": int(len(g)), "average": _r(g.v.mean())}
        if not daily:
            row["daytime"] = _r(g.v[g.h.isin(DAY_HOURS)].mean())
            row["night"] = _r(g.v[g.h.isin(NIGHT_HOURS)].mean())
            row["daily_swing"] = _r(g.groupby("day").v.agg(lambda x: x.max() - x.min()).mean())
            row["swings_per_day"] = _r(rev / max(ndays, 1), 1)
            row["large_jumps_per_day"] = _r(g.big.sum() / max(ndays, 1), 1)
        else:
            row["swings_per_day"] = None
        row["stuck_hours"] = _r(g.stuck.sum() * interval / 60, 1)
        row["missing_hours"] = _r(g.miss.sum(), 1)
        if "ext" in g:
            row["extreme_pct"] = _r(100 * g.ext.mean(), 1)
        row["same_time_flag_pct"] = _r(100 * np.nanmean(g.stf.astype(float)), 1)
        rows.append(row)
    return rows


# ------------------------------------------------------------------ signals
def signals(rows: list[dict], fc: dict, st_pct: float, eng_pct: float | None, values: pd.Series, units: str, daily: bool):
    out = []
    full = [r for r in rows if r["full"]]
    level = float(values.std()) if len(values) > 1 else 0.0
    byk = {r["key"]: r for r in rows}
    # year-on-year
    metrics = [("daytime", "daytime average"), ("night", "night average")] if not daily else [("average", "monthly average")]
    cands = []
    for r in full:
        y, mm = r["key"].split("-")
        prev = byk.get(f"{int(y) - 1}-{mm}")
        if not prev or not prev["full"]:
            continue
        for k, label in metrics:
            a, b = r.get(k), prev.get(k)
            if a is None or b is None:
                continue
            dlt = a - b
            if abs(dlt) >= 0.25 * level:
                cands.append((dlt, r, prev, k, label))
    shown = set()
    for dlt, r, prev, k, label in sorted(cands, key=lambda c: -abs(c[0])):
        if (k, dlt > 0) in shown or len(shown) >= 2:
            continue
        shown.add((k, dlt > 0))
        out.append({"priority": "Medium", "title": "Year-on-year change",
                    "text": f"{r['month']} {label} was {_fmt(r[k], units)}, {'up' if dlt > 0 else 'down'} {_fmt(abs(dlt), units)} "
                            f"from {prev['month']} ({_fmt(prev[k], units)}). A setpoint or schedule change is the usual explanation "
                            "- a hypothesis to check."})
    if not daily and full:
        r = full[-1]
        y, mm = r["key"].split("-")
        prev = byk.get(f"{int(y) - 1}-{mm}")
        if prev and prev.get("swings_per_day") and r.get("swings_per_day") and r["swings_per_day"] >= 1.3 * prev["swings_per_day"]:
            out.append({"priority": "High", "title": "More up/down swings than last year",
                        "text": f"{r['month']} had {_fmt(r['swings_per_day'])} up/down swings per day against {_fmt(prev['swings_per_day'])} in "
                                f"{prev['month']} ({round(100 * (r['swings_per_day'] / prev['swings_per_day'] - 1))}% more). More frequent up/down "
                                "movement can mean control-loop hunting or short cycling - a hypothesis to check."})

    def trend(key, label, prio):
        if len(full) < 6:
            return
        recent = [r[key] for r in full[-3:] if r.get(key) is not None]
        before = [r[key] for r in full[-9:-3] if r.get(key) is not None]
        if len(recent) < 2 or len(before) < 3:
            return
        a, b = float(np.mean(recent)), float(np.mean(before))
        if b > 0 and a >= 1.3 * b:
            out.append({"priority": prio, "title": f"Rising {label}",
                        "text": f"Average {label} in the last 3 months ({full[-3]['month']} to {full[-1]['month']}) is "
                                f"{_fmt(a)} per day, {round(100 * (a / b - 1))}% above the 6 months before ({_fmt(b)}). "
                                + ("More frequent up/down movement can mean control-loop hunting or short cycling - a hypothesis to check."
                                   if key == "swings_per_day" else "A wider daily range means harder recovery each day - check schedules and setpoints.")})
    if not daily:
        trend("swings_per_day", "up/down swings", "High")
        trend("daily_swing", "daily swing", "Medium")
    stuck = [r for r in rows if (r.get("stuck_hours") or 0) >= 24]
    if stuck:
        out.append({"priority": "Medium", "title": "Stuck readings",
                    "text": "Readings did not change for 24 hours or more in total in " + ", ".join(r["month"] for r in stuck[:6])
                            + (" and more" if len(stuck) > 6 else "") + " - check the sensor and how the data is exported."})
    miss = [r for r in rows if (r.get("missing_hours") or 0) >= 24]
    if miss:
        out.append({"priority": "Medium", "title": "Missing data",
                    "text": "24 hours or more of readings are missing in " + ", ".join(f"{r['month']} ({_fmt(r['missing_hours'])} h)" for r in miss[:6])
                            + " - check communication with the meter or controller."})
    if fc.get("available") and fc.get("warning_runs"):
        w = fc["warnings"][-1]
        out.append({"priority": "High" if fc["warning_runs"] >= 3 else "Medium", "title": "Early warning",
                    "text": f"In the last 7 days readings left the expected range (±{_fmt(fc['range_plus_minus'], units)}) "
                            f"{fc['warning_runs']} time(s) for {fc['min_run']} or more readings in a row; latest "
                            f"{w['time']} to {w['until']}: {_fmt(w['value'], units)} where about {_fmt(w['expected'], units)} was expected."})
    if eng_pct is not None and st_pct is not None and eng_pct > 2 * max(st_pct, 0.1):
        out.append({"priority": "Low", "title": "Most flags follow the regular schedule",
                    "text": f"The analysis flags {_fmt(eng_pct)}% of readings as Extreme, but only {_fmt(st_pct)}% stand out against "
                            "the same weekday and time in the previous 4 weeks: most flags are the normal daily schedule."})
    order = {"High": 0, "Medium": 1, "Low": 2}
    return sorted(out, key=lambda s: order[s["priority"]])


# ------------------------------------------------------------------ entry
def compute_insights(df: pd.DataFrame, units: str = "") -> dict:
    d = _prepare(df)
    if len(d) < 50:
        return {"available": False, "reason": "Too few readings for trends (at least 50 are needed)."}
    interval = _interval_minutes(d)
    daily = math.isfinite(interval) and interval >= 1440 * 0.9
    st = same_time(d, interval, daily)
    rows = monthly(d, st, interval, daily)
    fc = forecast(d, st, interval, daily, units)
    st_pct = _r(100 * np.nanmean(st["flag"].astype(float)), 1)
    eng_pct = _r(100 * d["ext"].mean(), 1) if "ext" in d else None
    sig = signals(rows, fc, st_pct, eng_pct, d.v, units, daily)
    try:
        from app.services.equipment_health import compute_health
        health = compute_health(d, rows, interval, daily, units)
    except Exception as exc:  # noqa: BLE001 - the trends are still useful without it
        health = {"available": False, "reason": f"Equipment health not calculated: {exc}"}
    if health.get("signals"):
        order = {"High": 0, "Medium": 1, "Low": 2}
        sig = sorted(sig + health["signals"], key=lambda x: order[x["priority"]])
    return {"available": True, "units": units, "interval_minutes": _r(interval, 2), "daily_data": daily,
            "period": [str(d.ts.min())[:16], str(d.ts.max())[:16]],
            "monthly": rows, "same_time": {"flag_pct": st_pct, "engine_extreme_pct": eng_pct,
                                           "rule": "same weekday and time, median of the previous 4 weeks; |z| >= 3"},
            "forecast": fc, "signals": sig, "health": health,
            "definitions": {"daytime": "12:00-17:59", "night": "23:00-06:59",
                            "swings_per_day": "changes of direction (up to down or down to up) per day",
                            "large_jumps_per_day": "changes larger than the top 5% of all changes",
                            "stuck_hours": "hours in runs of an unchanged value (6+ readings or a quarter of a day)",
                            "missing_hours": "hours in gaps longer than 3 reading intervals",
                            "recovery_min": "morning recovery: minutes from 20% to 80% of the way from the night level "
                                            "(01:00-05:59) to the occupied level (12:00-17:59), 03:00-12:00",
                            "cycles_per_day": "up/down cycles per day with a move of at least 3 typical steps (noise ignored)"}}


def compact(ins: dict) -> dict:
    """Smaller copy for the AI (monthly rows without the bookkeeping fields)."""
    if not ins.get("available"):
        return ins
    keep = dict(ins)
    keep["monthly"] = [{k: v for k, v in r.items() if k not in ("key", "full", "days")} for r in ins["monthly"]]
    if isinstance(ins.get("health"), dict):   # its signals are already in "signals"
        keep["health"] = {k: v for k, v in ins["health"].items() if k != "signals"}
    return keep
