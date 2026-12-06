"""
equipment_health.py - equipment health measures and trend tests (no machine learning).

Added to trend_insights.compute_insights as ins["health"]; its signals join the
trend signals. Everything is calculated from the readings and the monthly rows:

  recovery      morning recovery time (sub-daily data with a daily schedule):
                for each day, night level = median 01:00-05:59, occupied level =
                median 12:00-17:59. Days whose two levels differ by at least
                4 x the typical step between readings qualify. Recovery starts at
                the last reading (03:00-12:00) still within 20% of the way from the
                night level and ends at the first later reading 80% of the way to
                the occupied level. Days that never get 80% of the way by noon are
                "not recovered by noon". Works for heating (night lower) and
                cooling (night higher) - the direction is taken per day.
  cycles        significant up/down cycles per day: direction changes of at least
                3 x the typical step (a hysteresis filter, so sensor noise does not
                count); 2 changes = 1 cycle. Frequent cycles can mean short cycling
                or control-loop hunting.
  trend tests   Mann-Kendall test (two-sided, tie-corrected) and Theil-Sen slope on
                the full months of each health measure; significant at p < 0.05.
                Monthly data has seasons, so a trend over less than two years can
                be seasonal - compare with the year-on-year figures.
  projection    for a significant worsening trend: the month the fitted line
                reaches 1.5 x (or, for a falling rate, 1/1.5 of) the measure's level
                in the first 6 full months.
  rate / depth  recovery rate = 60% of the setback depth / recovery hours; setback
                depth = |occupied - night level|. Longer recovery with a falling
                rate points to capacity; with a deeper setback, to the schedule.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

NIGHT = range(1, 6)          # night level: 01:00-05:59
OCCUPIED = range(12, 18)     # occupied level: 12:00-17:59
MORNING = (3, 12)            # recovery is looked for between 03:00 and 12:00
LEVEL_STEPS = 4              # night / occupied must differ by 4 typical steps
CYCLE_STEPS = 3              # a cycle needs a move of 3 typical steps
MIN_MONTHS = 6               # full months needed for a trend test
P_SIGNIFICANT = 0.05
LIMIT_FACTOR = 1.5           # projection target: 1.5 x the first 6 months

MEASURES = [  # key, label, unit, worse when rising, priority when worsening
    ("recovery_min", "morning recovery time", "min", True, "High"),
    ("recovery_rate", "recovery rate", "u/h", False, "High"),
    ("not_recovered_pct", "days not recovered by noon", "%", True, "High"),
    ("setback_depth", "setback depth (occupied minus night level)", "u", True, "Low"),
    ("cycles_per_day", "significant up/down cycles per day", "", True, "High"),
    ("daily_swing", "daily swing", "u", True, "Medium"),
    ("same_time_flag_pct", "readings unusual for their weekday and time", "%", True, "Medium"),
    ("stuck_hours", "stuck-reading hours", "h", True, "Medium"),
    ("missing_hours", "missing-data hours", "h", True, "Medium"),
]


def _r(x, n=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if not math.isfinite(x) else round(x, n)


def typical_step(v: np.ndarray) -> float:
    d = np.abs(np.diff(v))
    d = d[np.isfinite(d) & (d > 0)]
    return float(np.median(d)) if len(d) else 0.0


# ------------------------------------------------------------------ recovery
def recovery_days(d: pd.DataFrame, step: float) -> pd.DataFrame:
    """One row per qualifying day: day, direction, night, occupied, minutes (NaN = not by noon), start."""
    out = []
    if step <= 0:
        return pd.DataFrame(columns=["day", "direction", "night", "occupied", "minutes", "start", "depth", "rate"])
    for day, g in d.groupby(d.ts.dt.normalize()):
        h = g.ts.dt.hour
        nv, ov = g.v[h.isin(NIGHT)], g.v[h.isin(OCCUPIED)]
        if len(nv) < 3 or len(ov) < 3:
            continue
        night, occ = float(nv.median()), float(ov.median())
        diff = occ - night
        if abs(diff) < LEVEL_STEPS * step:
            continue
        m = g[(h >= MORNING[0]) & (h < MORNING[1])]
        if len(m) < 3:
            continue
        prog = ((m.v - night) / diff).to_numpy(float)
        ts = m.ts.to_numpy()
        reached = np.flatnonzero(prog >= 0.8)
        if not len(reached):
            out.append({"day": day, "direction": "up" if diff > 0 else "down", "night": night, "occupied": occ,
                        "minutes": np.nan, "start": None})
            continue
        end = int(reached[0])
        low = np.flatnonzero(prog[:end] <= 0.2)
        if not len(low):          # already on the way up at 03:00: start unknown, skip the day
            continue
        start = int(low[-1])
        mins = (ts[end] - ts[start]) / np.timedelta64(1, "m")
        out.append({"day": day, "direction": "up" if diff > 0 else "down", "night": night, "occupied": occ,
                    "minutes": float(mins), "start": pd.Timestamp(ts[start]).strftime("%H:%M")})
    cols = ["day", "direction", "night", "occupied", "minutes", "start"]
    r = pd.DataFrame(out, columns=cols)
    r["depth"] = (r["occupied"] - r["night"]).abs()
    # recovery rate: the 60% of the setback covered (20% -> 80%) per hour; 0 minutes -> not a real recovery
    r["rate"] = np.where(r["minutes"] > 0, 0.6 * r["depth"] / (r["minutes"] / 60.0), np.nan)
    return r


# ------------------------------------------------------------------ cycles
def cycle_turns(v: np.ndarray, threshold: float) -> np.ndarray:
    """True at each peak or trough where the direction turns after a move of at least
    `threshold` (zigzag / hysteresis filter: smaller wiggles are ignored)."""
    n = len(v)
    turn = np.zeros(n, bool)
    fin = np.flatnonzero(np.isfinite(v))
    if len(fin) < 3 or threshold <= 0:
        return turn
    hi = lo = ext = int(fin[0])
    trend = 0                                   # +1 rising, -1 falling, 0 not known yet
    for i in fin[1:]:
        x = v[i]
        if trend == 0:
            if x > v[hi]:
                hi = i
            if x < v[lo]:
                lo = i
            if v[hi] - v[lo] >= threshold:
                trend, ext = (1, hi) if hi > lo else (-1, lo)
        elif trend == 1:
            if x >= v[ext]:
                ext = i
            elif v[ext] - x >= threshold:
                turn[ext] = True
                trend, ext = -1, i
        else:
            if x <= v[ext]:
                ext = i
            elif x - v[ext] >= threshold:
                turn[ext] = True
                trend, ext = 1, i
    return turn


# ------------------------------------------------------------------ trend test
def mann_kendall(y: list[float]) -> tuple[float, float]:
    """(S statistic, two-sided p-value) with the tie correction."""
    y = np.asarray(y, float)
    n = len(y)
    s = 0.0
    for i in range(n - 1):
        s += np.sign(y[i + 1:] - y[i]).sum()
    _, counts = np.unique(y, return_counts=True)
    var = (n * (n - 1) * (2 * n + 5) - sum(c * (c - 1) * (2 * c + 5) for c in counts)) / 18.0
    if var <= 0:
        return s, 1.0
    z = (s - 1) / math.sqrt(var) if s > 0 else (s + 1) / math.sqrt(var) if s < 0 else 0.0
    return s, math.erfc(abs(z) / math.sqrt(2))


def theil_sen(x: list[float], y: list[float]) -> tuple[float, float]:
    """(slope, intercept): median of the pairwise slopes, median of y - slope x."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    sl = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(x)) for j in range(i + 1, len(x)) if x[j] != x[i]]
    if not sl:
        return 0.0, float(np.median(y))
    b = float(np.median(sl))
    return b, float(np.median(y - b * x))


def trend_tests(rows: list[dict], units: str) -> list[dict]:
    full = [r for r in rows if r.get("full")]
    out = []
    for key, label, unit, worse_up, prio in MEASURES:
        pts = [(pd.Period(r["key"], "M").ordinal, float(r[key]), r["month"]) for r in full if r.get(key) is not None]
        if len(pts) < MIN_MONTHS:
            continue
        x = [p[0] for p in pts]; y = [p[1] for p in pts]
        if np.ptp(y) == 0:
            continue
        s, p = mann_kendall(y)
        slope, icpt = theil_sen(x, y)
        sig = p < P_SIGNIFICANT and slope != 0
        direction = "rising" if sig and slope > 0 else "falling" if sig and slope < 0 else "no clear trend"
        worse = sig and ((slope > 0) == worse_up)
        u = units if unit == "u" else (f"{units}/h" if units else "per h") if unit == "u/h" else unit
        t = {"key": key, "measure": label, "unit": u, "months": len(pts), "first": pts[0][2], "last": pts[-1][2],
             "slope_per_month": _r(slope, 3), "p_value": _r(p, 4), "significant": bool(sig), "direction": direction,
             "worsening": bool(worse), "priority": prio, "projection": None}
        if worse:
            base = float(np.mean(y[:6]))
            now = icpt + slope * x[-1]
            if base > 0:
                limit = LIMIT_FACTOR * base if slope > 0 else base / LIMIT_FACTOR
                factor = f"{LIMIT_FACTOR:g} x" if slope > 0 else f"1/{LIMIT_FACTOR:g} of"
                if (now >= limit) if slope > 0 else (now <= limit):
                    t["projection"] = {"limit": _r(limit), "already": True, "text":
                                       f"already {'above' if slope > 0 else 'below'} {factor} its level in the first 6 months ({_fmt(base, u)})"}
                else:
                    months = math.ceil((limit - now) / slope)
                    when = (pd.Period(ordinal=x[-1], freq="M") + months).strftime("%b %Y")
                    t["projection"] = {"limit": _r(limit), "already": False, "months": int(months), "month": when, "text":
                                       f"at this rate it reaches {_fmt(limit, u)} ({factor} its level in the first "
                                       f"6 months) around {when}"}
        out.append(t)
    return out


def _fmt(v, u=""):
    if v is None:
        return "-"
    s = f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}".rstrip("0").rstrip(".")
    return s + ("%" if u == "%" else f" {u}" if u in ("min", "h") else u)


# ------------------------------------------------------------------ health score
# One 0-100 number per month: 100 = as healthy as the SAME month a year earlier (heating
# and cooling months behave very differently, so each month is compared like with like).
# Points are taken off for each health measure that is worse than a year before; data
# problems such as stuck or missing readings are left out - they say nothing about the
# equipment.
SCORE_PARTS = [  # key, label, points at most, how "worse" is measured, full points lost at
    ("recovery_min", "morning recovery time", 40, "ratio", 2.0),        # twice as long -> -40
    ("recovery_rate", "recovery rate", 20, "inverse", 2.0),             # half as fast -> -20
    ("cycles_per_day", "cycles per day", 15, "ratio", 2.0),             # twice as many -> -15
    ("not_recovered_pct", "days not recovered by noon", 15, "diff", 50.0),   # +50 points of days -> -15
    ("same_time_flag_pct", "unusual readings for the time", 10, "ratio", 2.0),
]
SERVICE_LEVEL = 60       # below 60: service recommended
WATCH_LEVEL = 80         # 60-79: watch
MIN_SCORED_MONTHS = 4


def _worse(how: str, v: float, b: float, full_at: float) -> float | None:
    if how == "ratio":
        return None if b <= 0 else (v / b - 1) / (full_at - 1)
    if how == "inverse":
        return None if b <= 0 else ((b / v - 1) / (full_at - 1) if v > 0 else 1.0)
    return (v - b) / full_at


def health_score(rows: list[dict]) -> dict:
    full = {r["key"]: r for r in rows if r.get("full")}
    if not any(r.get("recovery_min") is not None or r.get("cycles_per_day") is not None for r in full.values()):
        return {"available": False, "reason": "No equipment measures (recovery or cycling) for this data."}
    label = {p[0]: p[1] for p in SCORE_PARTS}
    scored = []
    for key in sorted(full):
        r = full[key]
        prev = full.get(str(pd.Period(key, "M") - 12))
        if prev is None:
            continue
        lost = have = 0.0
        detail = {}
        for k, lab, pts, how, full_at in SCORE_PARTS:
            v, b = r.get(k), prev.get(k)
            if v is None or b is None:
                continue
            w = _worse(how, float(v), float(b), full_at)
            if w is None:
                continue
            w = min(max(w, 0.0), 1.0)
            lost += pts * w; have += pts
            detail[k] = _r(pts * w, 1)
        if have >= 40:                                      # at least the recovery or rate + cycles parts
            sc = 100 * (1 - lost / have)
            r["health_score"] = _r(sc, 0)
            scored.append({"month": r["month"], "key": key, "score": _r(sc, 0), "points_lost": detail})
    if len(scored) < MIN_SCORED_MONTHS:
        return {"available": False, "reason": f"Needs at least {MIN_SCORED_MONTHS} months that have the same month a year earlier (13+ months of data)."}
    cur = scored[-1]["score"]
    avg3 = float(np.mean([m["score"] for m in scored[-3:]]))          # the status uses 3 months: one month is noisy
    status = "Good" if avg3 >= WATCH_LEVEL else "Watch" if avg3 >= SERVICE_LEVEL else "Service recommended"
    x = [pd.Period(m["key"], "M").ordinal for m in scored]
    yv = [m["score"] for m in scored]
    _, pval = mann_kendall(yv) if len(yv) >= 3 else (0, 1.0)
    slope, icpt = theil_sen(x, yv)
    sig = pval < P_SIGNIFICANT and slope != 0
    proj = None
    if sig and slope < 0:
        now = icpt + slope * x[-1]
        if now <= SERVICE_LEVEL:
            proj = {"already": True, "text": f"already at or below the service level ({SERVICE_LEVEL})"}
        else:
            months = math.ceil((now - SERVICE_LEVEL) / -slope)
            when = (pd.Period(ordinal=x[-1], freq="M") + months).strftime("%b %Y")
            proj = {"already": False, "months": int(months), "month": when,
                    "text": f"at this rate it reaches the service level ({SERVICE_LEVEL}) around {when}"}
    lost3 = {}
    for m in scored[-3:]:
        for k, v in m["points_lost"].items():
            lost3[k] = lost3.get(k, 0.0) + (v or 0.0)
    worst = max(lost3.items(), key=lambda kv: kv[1]) if lost3 else None
    return {"available": True, "current": cur, "current_month": scored[-1]["month"], "status": status,
            "average_last_3": _r(avg3, 0),
            "monthly": [{"month": m["month"], "score": m["score"], "points_lost": m["points_lost"]} for m in scored],
            "slope_per_month": _r(slope, 2), "p_value": _r(pval, 4),
            "direction": "falling" if sig and slope < 0 else "rising" if sig and slope > 0 else "no clear trend",
            "projection": proj, "main_cause": label.get(worst[0]) if worst and worst[1] else None,
            "levels": {"watch": WATCH_LEVEL, "service": SERVICE_LEVEL},
            "status_rule": f"from the average of the last 3 months: {WATCH_LEVEL}+ good, {SERVICE_LEVEL}-{WATCH_LEVEL - 1} watch, "
                           f"below {SERVICE_LEVEL} service recommended",
            "rule": "100 = as healthy as the same month a year earlier; points off when a measure is worse: recovery "
                    "time 40, recovery rate 20, cycles 15, days not recovered by noon 15, unusual readings for the time 10 "
                    "(all points off at twice the earlier level, or 50 more percentage points of days not recovered)"}


# ------------------------------------------------------------------ entry
def compute_health(d: pd.DataFrame, rows: list[dict], interval: float, daily: bool, units: str = "") -> dict:
    """d: ts, v sorted (from trend_insights._prepare). Adds recovery_min, not_recovered_pct
    and cycles_per_day to the monthly rows (sub-daily data). Returns the health dict."""
    step = typical_step(d.v.to_numpy(float))
    res = {"available": True, "typical_step": _r(step, 4), "daily_data": daily,
           "recovery": {"available": False}, "cycles": {"available": False}}
    byk = {r["key"]: r for r in rows}
    if not daily and interval and interval <= 60 and step > 0:
        rec = recovery_days(d, step)
        if len(rec) >= 10:
            rec["m"] = pd.to_datetime(rec["day"]).dt.to_period("M").astype(str)
            for m, g in rec.groupby("m"):
                if m in byk:
                    byk[m]["recovery_min"] = _r(g.minutes.median(), 0) if g.minutes.notna().any() else None
                    byk[m]["not_recovered_pct"] = _r(100 * g.minutes.isna().mean(), 1)
                    byk[m]["setback_depth"] = _r(g.depth.median(), 2)
                    byk[m]["recovery_rate"] = _r(g.rate.median(), 2) if g.rate.notna().any() else None
            last30 = rec[pd.to_datetime(rec["day"]) > pd.to_datetime(rec["day"]).max() - pd.Timedelta(days=30)]
            res["recovery"] = {
                "available": True, "days": int(len(rec)),
                "median_min": _r(rec.minutes.median(), 0),
                "not_recovered_pct": _r(100 * rec.minutes.isna().mean(), 1),
                "last_30_days_median_min": _r(last30.minutes.median(), 0),
                "median_depth": _r(rec.depth.median(), 2), "median_rate_per_h": _r(rec.rate.median(), 2),
                "last_30_days_not_recovered_pct": _r(100 * last30.minutes.isna().mean(), 1) if len(last30) else None,
                "typical_start": (rec.start.dropna().mode().iat[0] if rec.start.notna().any() else None),
                "heating_days": int((rec.direction == "up").sum()), "cooling_days": int((rec.direction == "down").sum()),
                "rule": "night level 01:00-05:59, occupied level 12:00-17:59; from 20% to 80% of the way, 03:00-12:00"}
        else:
            res["recovery"] = {"available": False, "reason": "No clear daily schedule (night and occupied levels too close)."}
        turns = cycle_turns(d.v.to_numpy(float), CYCLE_STEPS * step)
        dd = d.assign(turn=turns, m=d.ts.dt.to_period("M").astype(str), day=d.ts.dt.normalize())
        for m, g in dd.groupby("m"):
            if m in byk:
                byk[m]["cycles_per_day"] = _r(g.turn.sum() / 2 / max(g.day.nunique(), 1), 1)
        res["cycles"] = {"available": True, "threshold": _r(CYCLE_STEPS * step, 4),
                         "per_day_overall": _r(turns.sum() / 2 / max(dd.day.nunique(), 1), 1),
                         "rule": f"direction changes after a move of at least {CYCLE_STEPS} typical steps; 2 changes = 1 cycle"}
    tests = trend_tests(rows, units)
    res["trend_tests"] = tests
    res["tested"] = len(tests)
    res["health_score"] = health_score(rows) if not daily else {"available": False, "reason": "Daily data has no equipment measures."}
    res["signals"] = health_signals(res, rows, tests, units)
    return res


def health_signals(res: dict, rows: list[dict], tests: list[dict], units: str) -> list[dict]:
    out = []
    for t in tests:
        if not t["worsening"]:
            continue
        txt = (f"{t['measure'][0].upper() + t['measure'][1:]} is {t['direction']}: about {_fmt(abs(t['slope_per_month']), t['unit'])} per month "
               f"over {t['months']} months ({t['first']} to {t['last']}; Mann-Kendall p = {t['p_value']:.3f}).")
        if t.get("projection"):
            txt += f" It is {t['projection']['text']}." if t["projection"].get("already") else f" {t['projection']['text'][0].upper() + t['projection']['text'][1:]}."
        txt += {"recovery_min": " Longer recovery can mean lost heating or cooling capacity, dirty coils or filters, or a later start - a hypothesis to check.",
                "not_recovered_pct": " The space is reaching its occupied level later - check capacity, the start time and the setback depth.",
                "cycles_per_day": " More cycling can mean short cycling or control-loop hunting - check the controller tuning and the equipment.",
                "recovery_rate": " A slower recovery rate can mean lost heating or cooling capacity - check coils, filters, airflow and staging.",
                }.get(t["key"], "")
        out.append({"priority": t["priority"], "title": f"Trend: {t['measure']}", "text": txt, "source": "health"})
    # recovery time and rate together say whether it is capacity or a deeper setback
    byk = {t["key"]: t for t in tests}
    rt, rr, sd = byk.get("recovery_min"), byk.get("recovery_rate"), byk.get("setback_depth")
    if rt and rt["worsening"]:
        if rr and rr["worsening"]:
            why = "The recovery rate is also falling, so the equipment is recovering more slowly - lost capacity is the more likely cause."
        elif sd and sd["direction"] == "rising":
            why = "The setback is also deeper while the recovery rate holds, so a schedule or setpoint change is the more likely cause."
        else:
            why = "The recovery rate has no clear trend, so check the start time and setback first, then capacity."
        for o in out:
            if o["title"] == "Trend: morning recovery time":
                o["text"] += " " + why
    hs = res.get("health_score") or {}
    if hs.get("available") and (hs["average_last_3"] < SERVICE_LEVEL or hs.get("projection")):
        txt = (f"Health score {hs['average_last_3']:g}/100 over the last 3 months against the same months a year earlier "
               f"({hs['status'].lower()}; {hs['current_month']}: {hs['current']:g}")
        txt += f"; main cause: {hs['main_cause']})." if hs.get("main_cause") else ")."
        if hs.get("projection"):
            p = hs["projection"]
            txt += f" Falling about {abs(hs['slope_per_month']):g} points a month - {p['text']}."
        out.append({"priority": "High" if hs["average_last_3"] < SERVICE_LEVEL or (hs.get("projection") or {}).get("months", 99) <= 6 else "Medium",
                    "title": "Equipment health score", "text": txt, "source": "health"})
    rec = res.get("recovery") or {}
    lp = rec.get("last_30_days_not_recovered_pct")
    if rec.get("available") and lp is not None and lp >= 20:
        out.append({"priority": "High" if lp >= 40 else "Medium", "title": "Late recovery",
                    "text": f"In the last 30 days the space did not get 80% of the way to its occupied level by noon on {_fmt(lp, '%')} "
                            "of the scheduled days - check capacity, the start time and the setback depth.", "source": "health"})
    return out
