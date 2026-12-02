"""
app_evaluation.py - "Application Performance Evaluation" report for the current analysis.

Rates how well the application works on this data as an analytics, forecasting
and predictive-maintenance tool, with the evidence from this run:

  scores        rule-based, from this run's numbers (the rules are listed in the
                report's appendix): calculation accuracy (independent
                recalculation), data quality, anomaly detection (how many flags
                come from the regular schedule), context, forecasting (error of
                the next-day expected range), predictive maintenance (trend
                signals available), reports
  evidence      Extreme flags by hour of day vs the schedule-transition hours,
                same-time comparison, monthly daytime / night and up/down swings,
                trend signals, next-day forecast error
  roadmap       the improvements that matter most for this data, and the limits

build_evaluation(timestamps, values, result, ext, chg, weights, ...) -> (docx bytes, summary)
"""
from __future__ import annotations

import io
import json
import math
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from app.services.report_docx import Builder, MUTED, _bottom_rule, _run, _shade  # noqa: E402
from app.services.trend_insights import compute_insights  # noqa: E402

GREEN, YELLOW, RED, GREY, BLUE = "E6F4EA", "FEF7E0", "FCE8E6", "F1F3F4", "E8F0FE"
PRI = {"High": RED, "Medium": YELLOW, "Low": GREY}


def _score_fill(v: float) -> str:
    return GREEN if v >= 8 else YELLOW if v >= 5 else RED


def _clip(v, lo=1, hi=10):
    return int(max(lo, min(hi, round(v))))


def _build_info() -> str:
    try:
        p = Path(__file__).resolve().parents[1] / "static" / "build_info.json"
        b = json.loads(p.read_text(encoding="utf-8-sig"))
        return f"Build {b.get('build')}"
    except (OSError, ValueError):
        return ""


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=170, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def _style(ax, title):
    ax.set_title(title, loc="left", fontsize=10, fontweight="bold", color="#1f2a33")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.grid(axis="y", color="#e6e6e6", lw=0.6)
    ax.tick_params(labelsize=8)


def _transition_hours(t: pd.DataFrame) -> list[int]:
    """Hours where the typical value changes most from the hour before (schedule changes)."""
    prof = t.groupby(t.Timestamp.dt.hour)["Value"].median().reindex(range(24)).interpolate().bfill().ffill()
    step = (prof - prof.shift(1, fill_value=prof.iloc[-1])).abs()
    if step.max() <= 0:
        return []
    big = [h for h in range(24) if step[h] >= 0.4 * step.max()]
    hours = set()
    for h in big:                                  # the change and the two hours after it
        hours.update({h % 24, (h + 1) % 24, (h + 2) % 24})
    return sorted(hours)


def _anomaly_score(ext_in_tr: float, rd_in_tr: float, ext_pct: float) -> float:
    """Sub-daily anomaly-detection score (appendix): 10 - 8 x the excess share of flags in
    schedule-transition hours - 1 above 10% flagged; at most 9 (accuracy against confirmed
    faults is not known)."""
    excess = max(0.0, ext_in_tr - rd_in_tr) / max(100 - rd_in_tr, 1)
    return min(9.0, 10 - 8 * excess - (1 if ext_pct > 10 else 0))


def evaluate(timestamps, values, result, ext, chg, weights, units=""):
    """All numbers and scores of the evaluation (no document).
    "All sites" (several sensors): each sensor is evaluated on its own, as it was analysed;
    an area's score is the average over the sensors, and m["per_sensor"] keeps each one's."""
    from app.services.extreme_change_engine import split_by_group
    parts = split_by_group(timestamps, values, result)
    if parts:
        return _evaluate_sensors(parts, ext, chg, weights, units)
    from app.services.due_diligence import build_due_diligence
    t = result.table.loc[:, ~result.table.columns.duplicated(keep="last")].copy()
    t["Timestamp"] = pd.to_datetime(t["Timestamp"], errors="coerce")
    t = t.dropna(subset=["Timestamp"])
    ins = compute_insights(t, units)
    _, dd = build_due_diligence(timestamps, values, result, ext, chg, weights, units=units)
    n = len(t)
    ext_flag = t["ExtremeFlag"].fillna(False).astype(bool) if "ExtremeFlag" in t else pd.Series(False, index=t.index)
    ext_pct = 100 * ext_flag.mean() if n else 0.0
    days = max((t.Timestamp.max() - t.Timestamp.min()).total_seconds() / 86400, 1)
    events = int((t["State"] == "Extreme triggered").sum()) if "State" in t else 0
    conf_pct = 100 * float((t["State"] == "Confirmed/Materialized Shift").mean()) if "State" in t else 0.0
    daily = bool(ins.get("daily_data"))
    m = {"readings": n, "days": days, "extreme_pct": ext_pct, "events": events, "events_per_day": events / days,
         "confirmed_pct": conf_pct, "daily": daily, "dd": dd, "ins": ins,
         "interval": ins.get("interval_minutes")}

    # schedule effect (sub-daily data only)
    if not daily:
        trans = _transition_hours(t)
        in_tr = t.Timestamp.dt.hour.isin(trans)
        m["transition_hours"] = trans
        m["readings_in_transition_pct"] = 100 * float(in_tr.mean()) if trans else 0.0
        m["extremes_in_transition_pct"] = 100 * float(ext_flag[in_tr].sum() / max(ext_flag.sum(), 1)) if trans else 0.0
        ev = t[t["State"] == "Extreme triggered"] if "State" in t else t.iloc[0:0]
        m["events_in_transition_pct"] = 100 * float(ev.Timestamp.dt.hour.isin(trans).mean()) if len(ev) and trans else 0.0
        m["extreme_by_hour"] = (100 * ext_flag.groupby(t.Timestamp.dt.hour).mean()).reindex(range(24)).fillna(0).tolist()
    st = ins.get("same_time") or {}
    m["same_time_pct"] = st.get("flag_pct")
    m["method"] = ext.baseline_method
    # what the schedule-aware baseline would give on the same data (when another method was used)
    m["alt"] = None
    if not daily and m.get("transition_hours") and ext.baseline_method != "sametime" and days >= 21:
        try:
            from dataclasses import replace
            from app.routes.api import run_analysis          # per site when "All sites" is chosen
            alt = run_analysis(timestamps, values, replace(ext, baseline_method="sametime"), chg, weights)
            at = alt.table.copy()
            at["Timestamp"] = pd.to_datetime(at["Timestamp"], errors="coerce")
            af = at["ExtremeFlag"].fillna(False).astype(bool)
            a_in = at.Timestamp.dt.hour.isin(m["transition_hours"])
            m["alt"] = {"extreme_pct": 100 * float(af.mean()),
                        "extremes_in_transition_pct": 100 * float(af[a_in].sum() / max(af.sum(), 1)),
                        "readings_in_transition_pct": 100 * float(a_in.mean())}
            m["alt"]["score"] = _anomaly_score(m["alt"]["extremes_in_transition_pct"], m["alt"]["readings_in_transition_pct"],
                                               m["alt"]["extreme_pct"])
        except Exception:  # noqa: BLE001 - the comparison is extra information only
            m["alt"] = None

    # ---------------- scores (rules in the appendix)
    S = {}
    S["Calculation accuracy"] = (10 if dd["calculations_ok"] else _clip(10 - dd["differences"], 2),
                                 "Independent recalculation: " + ("no differences" if dd["calculations_ok"] else f"{dd['differences']} check(s) differ"))
    S["Transparency"] = (9, "Every flag traces to a stated rule, window and threshold")
    dq = [f for f in dd["findings_list"] if not f["title"].startswith("AI report")]
    hi = sum(f["priority"] == "High" for f in dq); me = sum(f["priority"] == "Medium" for f in dq)
    S["Data quality (this file)"] = (_clip(10 - 2.5 * hi - 1 * me, 2),
                                     f"{hi} high and {me} medium data findings" if (hi or me) else "No data problems found")
    same = ext.baseline_method == "sametime"
    if not daily and m["transition_hours"]:
        a = _anomaly_score(m["extremes_in_transition_pct"], m["readings_in_transition_pct"], ext_pct)
        why = (f"{m['extremes_in_transition_pct']:.0f}% of Extreme flags fall in schedule-transition hours "
               f"({m['readings_in_transition_pct']:.0f}% of readings); {ext_pct:.1f}% of readings flagged"
               + ("; schedule-aware baseline" if same else ""))
    else:
        a = min(9, 8 + (1 if same else 0) - (2 if ext_pct > 10 else 0) - (1 if ext_pct > 20 else 0))
        why = f"{ext_pct:.1f}% of readings flagged Extreme" + ("; same-weekday baseline" if same else "")
    S["Anomaly detection on this data"] = (_clip(a, 2), why)
    if not daily:
        S["Context awareness"] = ((7, "Flags compare with the same weekday and time (schedule-aware); no outdoor temperature or setpoint")
                                  if same else (6, "Same-time comparison and hour-of-day AI report; no outdoor temperature or setpoint"))
    else:
        S["Context awareness"] = ((5, "Daily data compared with the same weekday; hour-of-day parts do not apply") if same
                                  else (4, "Daily data: no seasonal baseline; hour-of-day parts do not apply"))
    fc = ins.get("forecast") or {}
    sd = float(pd.to_numeric(t["Value"], errors="coerce").std()) if n > 1 else 0.0
    if fc.get("available") and sd > 0:
        ratio = fc["typical_error"] / sd
        bt = fc.get("backtest") or {}
        tested = (fc.get("engine") == "tested" and (bt.get("coverage_pct") or 0) >= 95
                  and len(fc.get("horizon") or []) >= 7)
        S["Forecasting"] = (_clip(3 + 4 * (1 - ratio) + (1 if tested else 0), 2, 8 if tested else 7),
                            f"Typical next-day error {fc['typical_error']}{units} ({100 * ratio:.0f}% of the data's spread)"
                            + (f"; tested on {bt.get('test_days')} past days, {bt.get('improvement_pct'):+g}% vs yesterday, "
                               f"range held {bt.get('coverage_pct')}%, 7-day forecast" if tested else "; rule-based, not tested on past days"))
    else:
        S["Forecasting"] = (1, fc.get("reason") or "No forecast available")
    months = [r for r in ins.get("monthly", []) if r.get("full")]
    sig = ins.get("signals", [])
    h = ins.get("health") or {}
    has_health = bool((h.get("recovery") or {}).get("available") or (h.get("cycles") or {}).get("available"))
    has_tests = bool(h.get("tested"))
    pdm = (3 + (1 if months else 0) + (1 if len(months) >= 13 else 0) + (1 if sig else 0)
           + (1 if has_health else 0) + (1 if has_tests else 0))
    S["Predictive maintenance"] = (_clip(pdm, 1, 8), f"{len(months)} full months of trends, {len(sig)} signal(s)"
                                   + ("; equipment health (recovery, cycling)" if has_health else "")
                                   + (f"; {h['tested']} health trend tests with projections" if has_tests else "")
                                   + ("; year-on-year comparison" if len(months) >= 13 else "") + "; rule-based")
    S["Reports and usability"] = (8, "Word / Excel reports, due diligence, trends report, questions, 3D charts, print")
    overall = round(float(np.mean([v[0] for v in S.values()])), 1)
    fp = round((S["Forecasting"][0] + S["Predictive maintenance"][0]) / 2, 1)
    m.update(scores=S, overall=overall, forecasting_pdm=fp)
    return m


def _evaluate_sensors(parts, ext, chg, weights, units) -> dict:
    ms = [(label, evaluate(ts, v, r, ext, chg, weights, units)) for label, ts, v, r in parts]
    main_label, main = max(ms, key=lambda x: x[1]["readings"])          # details: the sensor with most readings
    m = dict(main)
    short = lambda lab: lab.split(" · ")[0]                             # noqa: E731
    S = {}
    for area in main["scores"]:
        vals = [mm["scores"][area][0] for _, mm in ms]
        whys = [f"{short(lab)}: {mm['scores'][area][1]}" for lab, mm in ms]
        S[area] = (round(float(np.mean(vals)), 1), " | ".join(whys))
    dds = [mm["dd"] for _, mm in ms]
    m["dd"] = {"calculations_ok": all(d["calculations_ok"] for d in dds),
               "differences": sum(int(d["differences"]) for d in dds),
               "findings_list": [dict(f, title=f"{short(lab)}: {f['title']}") for (lab, _), d in zip(ms, dds)
                                 for f in d["findings_list"]]}
    m["readings"] = sum(mm["readings"] for _, mm in ms)
    m["scores"] = S
    m["overall"] = round(float(np.mean([v[0] for v in S.values()])), 1)
    m["forecasting_pdm"] = round((S["Forecasting"][0] + S["Predictive maintenance"][0]) / 2, 1)
    m["per_sensor"] = [{"label": lab, "overall": mm["overall"], "readings": mm["readings"],
                        "scores": {k: v[0] for k, v in mm["scores"].items()}} for lab, mm in ms]
    m["detail_label"] = main_label
    return m


# ------------------------------------------------------------------ charts
def _chart_hours(m) -> bytes:
    fig, ax = plt.subplots(figsize=(8, 2.8))
    tr = set(m["transition_hours"])
    ax.bar(range(24), m["extreme_by_hour"], color=["#eb6834" if h in tr else "#7baaf7" for h in range(24)], width=0.75)
    ax.set_xticks(range(24)); ax.set_xlabel("Hour of day", fontsize=8); ax.set_ylabel("% flagged Extreme", fontsize=8)
    _style(ax, "Extreme flags by hour of day (orange = schedule-transition hours)")
    return _png(fig)


def _chart_monthly(ins, units) -> bytes | None:
    rows = ins.get("monthly") or []
    if len(rows) < 2:
        return None
    x = np.arange(len(rows)); lab = [r["month"] for r in rows]
    if ins.get("daily_data"):
        fig, ax = plt.subplots(figsize=(8, 2.8))
        ax.plot(x, [r.get("average") for r in rows], color="#2a78d6", marker="o", ms=3)
        ax.set_ylabel(units, fontsize=8); _style(ax, "Monthly average")
        ax.set_xticks(x); ax.set_xticklabels(lab, rotation=45, ha="right", fontsize=7)
        return _png(fig)
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 5), sharex=True)
    a1.plot(x, [r.get("daytime") for r in rows], color="#eb6834", marker="o", ms=3, label="Daytime (12-18 h)")
    a1.plot(x, [r.get("night") for r in rows], color="#2a78d6", marker="o", ms=3, label="Night (23-7 h)")
    a1.set_ylabel(units, fontsize=8); a1.legend(frameon=False, fontsize=8, ncol=2, loc="upper left")
    _style(a1, "Monthly daytime and night average")
    a2.bar(x, [r.get("swings_per_day") or 0 for r in rows], color="#7baaf7", width=0.7)
    a2.set_ylabel("per day", fontsize=8); _style(a2, "Up/down swings per day")
    a2.set_xticks(x); a2.set_xticklabels(lab, rotation=45, ha="right", fontsize=7)
    fig.tight_layout()
    return _png(fig)


def _chart_forecast(fc, units) -> bytes | None:
    errs = dict(fc.get("methods_error") or {})
    if not errs:
        return None
    fig, ax = plt.subplots(figsize=(6.5, 0.6 + 0.45 * len(errs)))
    names = list(errs); vals = [errs[k] for k in names]
    cols = ["#2a78d6" if k == fc.get("method") else "#7baaf7" for k in names]
    ax.barh(names, vals, color=cols)
    for i, v in enumerate(vals):
        ax.text(v, i, f" {v:.2f}{units}", va="center", fontsize=8)
    ax.invert_yaxis(); ax.set_xlabel(f"Average next-day error ({units})" if units else "Average next-day error", fontsize=8)
    ax.set_xlim(0, max(vals) * 1.25); _style(ax, "Next-day forecast error on this data (last 28 days)")
    ax.grid(axis="x", color="#e6e6e6", lw=0.6); ax.grid(axis="y", visible=False)
    return _png(fig)


# ------------------------------------------------------------------ document
def build_evaluation(timestamps, values, result, ext, chg, weights, *, location="", units="",
                     source_name="", value_column="Value") -> tuple[bytes, dict]:
    m = evaluate(timestamps, values, result, ext, chg, weights, units)
    ins, S, dd = m["ins"], m["scores"], m["dd"]
    u = units or ""
    per = ins.get("period") or ["", ""]
    loc = location or value_column
    B = Builder()
    B.p("Titanium Analytics", size=11, color=MUTED)
    title = B.doc.add_paragraph()
    _run(title, "Application Performance Evaluation", bold=True, size=20)
    _run(title, "\nAnalytics, forecasting and predictive maintenance", size=12, color=MUTED)
    sub = B.p(f"{loc}{f' ({u})' if u else ''}  |  {per[0][:10]} to {per[1][:10]}  |  {m['readings']:,} readings"
              + (f", every {m['interval']:g} min" if m.get("interval") else "") + (f"  |  {_build_info()}" if _build_info() else ""),
              size=10, color=MUTED)
    _bottom_rule(sub)
    B.footer(f"Application performance evaluation  |  {loc}")

    # verdict
    B.h1("Verdict")
    calc_ok = dd["calculations_ok"]
    lead = ("Titanium Analytics is an accurate, transparent anomaly detector on this data"
            if calc_ok else "The calculations on this data need checking")
    pdm_txt = ("an early-stage forecasting and predictive-maintenance tool" if m["forecasting_pdm"] < 5
               else "a useful basic forecasting and predictive-maintenance tool" if m["forecasting_pdm"] < 6.5
               else "a solid rule-based forecasting and condition-monitoring tool")
    B.p(f"{lead}, and {pdm_txt} (about {m['forecasting_pdm']}/10). Overall score {m['overall']}/10.", bold_lead="")
    reasons = []
    if not m["daily"] and m.get("transition_hours") and m["extremes_in_transition_pct"] > m["readings_in_transition_pct"] + 15:
        reasons.append(f"{m['extremes_in_transition_pct']:.0f}% of Extreme flags come from the regular schedule changes")
    if ins.get("signals"):
        reasons.append(f"{len(ins['signals'])} trend signal(s) found, led by: {ins['signals'][0]['title'].lower()}")
    if (ins.get("forecast") or {}).get("available"):
        reasons.append(f"a simple next-day forecast is within about {ins['forecast']['typical_error']}{u} on average")
    if reasons:
        B.p("On this run: " + "; ".join(reasons) + ".")
    tb = B.table(["Area", "Score /10", "Why (this run)"], [[k, str(v[0]), v[1]] for k, v in S.items()]
                 + [["Overall", str(m["overall"]), "Average of the areas above"]], [2.0, 0.8, 3.7], first_col_bold=True)
    for row, v in zip(tb.rows[1:], [*S.values(), (m["overall"], "")]):
        _shade(row.cells[1], _score_fill(float(v[0])))
    if m.get("per_sensor"):
        B.p("This file holds several sensors. Each sensor was analysed, recalculated and scored on its own; the scores "
            "above are the average over the sensors (each sensor's reason after its name).", size=9.5, color=MUTED, italic=True)
        areas = list(S)
        short_area = {"Calculation accuracy": "Calc.", "Transparency": "Transp.", "Data quality (this file)": "Data",
                      "Anomaly detection on this data": "Anomaly", "Context awareness": "Context", "Forecasting": "Forecast",
                      "Predictive maintenance": "PdM", "Reports and usability": "Reports"}
        ts = B.table(["Sensor"] + [short_area.get(a, a) for a in areas] + ["Overall"],
                     [[p_["label"]] + [f"{p_['scores'][a]:g}" for a in areas] + [f"{p_['overall']:g}"] for p_ in m["per_sensor"]],
                     [1.9] + [0.48] * len(areas) + [0.6], first_col_bold=True)
        for row, p_ in zip(ts.rows[1:], m["per_sensor"]):
            for cell, a in zip(row.cells[1:], areas + ["Overall"]):
                _shade(cell, _score_fill(float(p_["overall"] if a == "Overall" else p_["scores"][a])))
        B.p(f"Sections 1-5 below show the details of {m['detail_label']} (the sensor with the most readings).",
            size=9.5, color=MUTED, italic=True)

    # 1 what was evaluated
    B.h1("1. What was evaluated")
    B.kv([["Source", source_name or "Current analysis"], ["Series", value_column],
          ["Period", f"{per[0]} to {per[1]}"],
          ["Readings", f"{m['readings']:,}" + (f", typical interval {m['interval']:g} min" if m.get("interval") else "")],
          ["Settings", f"{ext.baseline_method}, Window {ext.window}, K_E {ext.k_e}, K_P {ext.k_p}, N_P {ext.n_p}, N_M {ext.n_m}, "
                       f"K_M {ext.k_m}; ROC {chg.roc_window}/{chg.roc_baseline_window}, ROC_K {chg.roc_k}; Max time gap {ext.max_gap_minutes:g} min"],
          ["Method", "The analysis was re-run, recalculated independently (due diligence), and its flags, trends and "
                     "forecast error were measured on this data. Scores follow the rules in the appendix."]])

    # 2 strengths
    B.h1("2. What the application does well here")
    B.bullet(("no differences in an independent recalculation of every result." if calc_ok
              else f"{dd['differences']} check(s) differ in the independent recalculation - see the due diligence report."),
             bold_lead="Calculations: ")
    B.bullet("every flag shows the rule, window and threshold behind it.", bold_lead="Transparency: ")
    dq_titles = [f["title"] for f in dd["findings_list"] if not f["title"].startswith("AI report")]
    B.bullet(("found " + ", ".join(t.lower() for t in dq_titles[:4]) + ".") if dq_titles else "no data problems in this file.",
             bold_lead="Data checks: ")
    if m["same_time_pct"] is not None:
        B.bullet(f"against the same weekday and time over the previous 4 weeks, {m['same_time_pct']}% of readings stand out "
                 f"(the analysis flags {m['extreme_pct']:.1f}%).", bold_lead="Same-time comparison: ")
    if ins.get("signals"):
        B.bullet(f"{len(ins['signals'])} signal(s) with priority, e.g. \"{ins['signals'][0]['text']}\"", bold_lead="Trend signals: ")

    # 3 schedule / flags
    if not m["daily"] and m.get("transition_hours"):
        B.h1("3. How many flags come from the regular schedule")
        hrs = ", ".join(str(h) for h in m["transition_hours"])
        if m["method"] == "sametime":
            B.p(f"The analysis compares each reading with the same weekday and time over the previous {ext.same_time_weeks} weeks "
                f"(schedule-aware baseline), so the regular schedule changes (around hours {hrs}) are normal unless they differ "
                "from previous weeks.")
        else:
            B.p(f"The analysis compares each reading with the previous {ext.window} readings. Regular schedule changes "
                f"(around hours {hrs}) then look abnormal.")
        B.image(_chart_hours(m), 6.2)
        B.table(["Measure", "Value"], [
            ["Readings in schedule-transition hours", f"{m['readings_in_transition_pct']:.0f}%"],
            ["Extreme flags in those hours", f"{m['extremes_in_transition_pct']:.0f}%"],
            ["Events per day", f"{m['events_per_day']:.1f} ({m['events_in_transition_pct']:.0f}% start at a transition)"],
            ["Readings in a Confirmed/Materialized Shift", f"{m['confirmed_pct']:.0f}%"],
            ["Flagged against the same weekday and time (previous 4 weeks)", f"{m['same_time_pct']}% (analysis: {m['extreme_pct']:.1f}%)"]],
            [4.0, 2.5], first_col_bold=True)
        if m.get("alt"):
            a = m["alt"]
            B.p(f"With the Same weekday & time baseline on this data: {a['extreme_pct']:.1f}% of readings flagged, "
                f"{a['extremes_in_transition_pct']:.0f}% of them in schedule-transition hours "
                f"({a['readings_in_transition_pct']:.0f}% of readings) - anomaly-detection score about {a['score']:.0f}/10 "
                f"instead of {S['Anomaly detection on this data'][0]:.0f}. Choose it under Baseline method to use it.",
                bold_lead="Schedule-aware alternative: ")
    else:
        B.h1("3. Flags on this data")
        B.p(f"{m['extreme_pct']:.1f}% of readings are flagged Extreme and {m['confirmed_pct']:.0f}% are in a Confirmed/Materialized Shift; "
            f"{m['events_per_day']:.2f} events per day. With one reading per day there is no daily schedule; seasonal changes are the main source of flags.")

    # 4 trends
    B.h1("4. Trends and maintenance signals")
    ch = _chart_monthly(ins, u)
    if ch:
        B.image(ch, 6.2)
    if ins.get("signals"):
        ts = B.table(["Priority", "Signal", "Detail"], [[s["priority"], s["title"], s["text"]] for s in ins["signals"]], [0.8, 1.6, 4.1])
        for row, s in zip(ts.rows[1:], ins["signals"]):
            _shade(row.cells[0], PRI[s["priority"]])
    else:
        B.p("No year-on-year changes, rising oscillation, stuck or missing data or early warnings were found.")
    h = ins.get("health") or {}
    rec, cyc = h.get("recovery") or {}, h.get("cycles") or {}
    if rec.get("available") or cyc.get("available") or h.get("trend_tests"):
        B.h2("Equipment health")
        rows_h = []
        if rec.get("available"):
            rows_h += [["Morning recovery time (median)", f"{rec['median_min']:g} min overall, {rec.get('last_30_days_median_min') or '-'} min in the last 30 days"],
                       ["Recovery rate (median)", f"{rec.get('median_rate_per_h')}{u}/h; setback depth {rec.get('median_depth')}{u}"],
                       ["Not recovered by noon", f"{rec['not_recovered_pct']:g}% of scheduled days "
                                                 f"({rec.get('last_30_days_not_recovered_pct')}% in the last 30 days)"]]
        if cyc.get("available"):
            rows_h.append(["Significant cycles per day", f"{cyc['per_day_overall']:g} (moves of {cyc['threshold']:g}{u} or more)"])
        hs = h.get("health_score") or {}
        if hs.get("available"):
            rows_h.insert(0, ["Health score (vs the same months a year earlier)",
                              f"{hs['average_last_3']:g}/100 over the last 3 months - {hs['status']}"
                              + (f"; main cause: {hs['main_cause']}" if hs.get("main_cause") else "")
                              + (f"; {hs['projection']['text']}" if hs.get("projection") else "")])
        if rows_h:
            B.table(["Measure", "Value"], rows_h, [2.6, 3.9], first_col_bold=True)
        tt = h.get("trend_tests") or []
        if tt:
            tb = B.table(["Measure", "Trend", "Per month", "p", "Outlook"],
                         [[t["measure"], t["direction"], f"{t['slope_per_month']:+g} {t['unit']}".strip(), f"{t['p_value']:.3f}",
                           (t["projection"] or {}).get("text", "-") if t["worsening"] else "-"] for t in tt],
                         [1.9, 0.9, 0.9, 0.6, 2.2])
            for row, t in zip(tb.rows[1:], tt):
                if t["worsening"]:
                    _shade(row.cells[1], PRI[t["priority"]])
            B.p("Mann-Kendall trend test and Theil-Sen slope on the full months; significant at p < 0.05. "
                "Monthly data has seasons, so compare a trend with the year-on-year figures.", size=8.5, color=MUTED, italic=True)

    # 5 forecasting
    B.h1("5. Forecasting")
    fc = ins.get("forecast") or {}
    if fc.get("available"):
        cf = _chart_forecast(fc, u)
        if cf:
            B.image(cf, 5.4)
        from app.services.forecasting import describe
        B.p(describe(fc, u) + f" Early warnings ({fc['min_run']}+ readings in a row outside the range) in the last 7 days: "
            f"{fc['warning_runs']}.")
        if fc.get("horizon"):
            B.table(["Days ahead"] + [str(h["day"]) for h in fc["horizon"]],
                    [["Typical error" + (f" ({u})" if u else "")] + [f"{h['typical_error']}" for h in fc["horizon"]],
                     ["Range ±" + (f" ({u})" if u else "")] + [f"{h['range_plus_minus']}" for h in fc["horizon"]]],
                    [1.6] + [0.7] * len(fc["horizon"]), first_col_bold=True)
        B.p("The rest of the error comes from what past readings cannot show - outdoor temperature and setpoint or schedule "
            "changes. Adding an outdoor temperature column is the next step for a tighter forecast.", size=9, color=MUTED, italic=True)
    else:
        B.p(fc.get("reason") or "Not enough history for a forecast.")

    # 6 roadmap
    B.h1("6. Roadmap for this data")
    road = []
    if (not m["daily"] and m.get("transition_hours") and m["method"] != "sametime"
            and m["extremes_in_transition_pct"] > m["readings_in_transition_pct"] + 15):
        road.append(["High", "Use the schedule-aware baseline",
                     "Choose Baseline method = Same weekday & time (already in the app); removes most schedule flags"
                     + (f" ({m['alt']['extreme_pct']:.1f}% flagged instead of {m['extreme_pct']:.1f}%)" if m.get("alt") else "")])
    if m["daily"]:
        road.append(["High", "Seasonal baseline for daily data", "Compare with the same season / weekday; skip hour-of-day analysis"])
    if any(f["title"].startswith(("Data outage", "Flat", "Stuck")) or "gap" in f["title"] for f in dd["findings_list"]):
        road.append(["High", "Data-quality gating", "Exclude outages, stuck and missing periods from the baseline and from alerts"])
    road.append(["Medium", "Weather in the forecast", f"Add outdoor temperature (a column or a weather service) to narrow the expected range (±{fc.get('range_plus_minus', '-')}{u})"])
    road.append(["Medium", "Trend alerts", "Send an e-mail when a health trend worsens (the trends and tests are calculated now)"
                 if (h.get("trend_tests") or []) else "Score each unit monthly; alert on worsening trends, not single readings"])
    road.append(["Medium", "Feedback buttons", "\"Real fault / false alarm\" to measure accuracy and tune thresholds per site"])
    road.append(["Low", "More signals", "Setpoint, fan status, valve position, outdoor temperature, energy"])
    tr = B.table(["Priority", "Addition", "What it gives"], road, [0.8, 1.9, 3.8])
    for row, r in zip(tr.rows[1:], road):
        _shade(row.cells[0], PRI[r[0]])

    # 7 limits
    B.h1("7. Limits of this evaluation")
    B.bullet("One series: without setpoint, equipment status or outdoor temperature the app can show that something changed, not why.")
    B.bullet("Scores are rule-based assessments from this run (appendix), not measured benchmarks; confirm signals against the building system and site logs.")
    if m["daily"]:
        B.bullet("Daily data: hour-of-day and Day/Night parts of the AI report do not apply.")

    B.h1("Final conclusion")
    B.p(("The processing logic is sound on this data: calculations are exact, flags are explainable and data problems are reported. "
         if calc_ok else "Calculation differences were found and must be explained first. ")
        + f"As a forecasting and predictive-maintenance tool it scores about {m['forecasting_pdm']}/10 here"
        + (f"; the next-day forecast is within about {fc['typical_error']}{u}" if fc.get("available") else "")
        + ". The roadmap above lists what would add the most for this data.")

    B.h1("Appendix: how the scores are set")
    B.table(["Area", "Rule"], [
        ["Calculation accuracy", "10 with no differences in the independent recalculation, minus 1 per differing check"],
        ["Transparency", "9 - every flag is rule-based and explained"],
        ["Data quality (this file)", "10 minus 2.5 per high and 1 per medium data finding"],
        ["Anomaly detection", "Sub-daily: 10 minus 8 x the excess share of Extreme flags in schedule-transition hours, minus 1 if over 10% flagged. Daily: 8 (+1 with the same-weekday baseline), minus 2 above 10% and 1 more above 20% flagged. At most 9: accuracy against confirmed faults is not known"],
        ["Context awareness", "6 for sub-daily data (same-time comparison, hour-of-day report), 7 when the flags use the schedule-aware baseline; 4 for daily data, 5 with the same-weekday baseline"],
        ["Forecasting", "3 + 4 x (1 - typical next-day error / spread of the data), between 2 and 7; +1 (at most 8) when the forecast is tested on past days it played no part in choosing, its range holds 95%+ of those readings and it forecasts 7 days ahead"],
        ["Predictive maintenance", "3, +1 with monthly trends, +1 with 13+ months (year on year), +1 with signals, +1 with equipment health measures (recovery time / cycling), +1 with health trend tests and projections; at most 8 (rule-based, no failure history)"],
        ["Reports and usability", "8"]], [1.8, 4.7], first_col_bold=True)
    B.p(f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} by the Extreme & Change Analytics Lab.", size=9, color=MUTED, italic=True)
    summary = {"overall": m["overall"], "forecasting_pdm": m["forecasting_pdm"],
               "scores": {k: v[0] for k, v in S.items()}, "score_list": [[k, v[0]] for k, v in S.items()],
               "signals": len(ins.get("signals", [])),
               "calculations_ok": calc_ok}
    return B.bytes(), summary
