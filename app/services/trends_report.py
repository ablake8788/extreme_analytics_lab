"""
trends_report.py - Word report for the "Trends, forecast and questions" panel.

Built from trend_insights.compute_insights (all figures calculated, no AI) plus
the questions asked in the panel and their answers:

    Summary
    1. Signals
    2. Monthly figures (table + chart)
    3. Equipment health (recovery time, cycling, trend tests with projections)
    4. Next-day expected range and early warnings (forecast error chart)
    5. Compared with the same weekday and time
    6. Questions and answers (only when questions were asked)
    Notes (definitions)
"""
from __future__ import annotations

from app.services.app_evaluation import _build_info, _chart_forecast, _chart_monthly
from app.services.report_docx import MUTED, Builder, _bottom_rule, _run, _shade

PRI_FILL = {"high": "FCE8E6", "medium": "FEF7E0", "low": "F1F3F4"}


def _num(v, n=2):
    if v is None:
        return "-"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.{n}f}"


def build_trends_report(ins: dict, *, location: str = "", units: str = "", source_name: str = "",
                        value_column: str = "Value", qa: list | None = None, series_chart: bytes | None = None,
                        series: list | None = None) -> bytes:
    """series_chart / series: files with Site / SensorID columns - the readings chart with one colour
    per site / SensorID, and [{group, sensor_id, row_count, extreme_periods}] for the Summary."""
    u = units or ""
    loc = location or value_column
    per = ins.get("period") or ["", ""]
    fc = ins.get("forecast") or {}
    sig = ins.get("signals") or []
    rows = ins.get("monthly") or []
    daily = bool(ins.get("daily_data"))
    qa = [x for x in (qa or []) if isinstance(x, dict) and str(x.get("question") or "").strip()]

    B = Builder()
    B.p("Titanium Analytics", size=11, color=MUTED)
    title = B.doc.add_paragraph()
    _run(title, "Trends, Forecast and Questions", bold=True, size=20)
    _run(title, "\nMonthly figures, next-day expected range, early warnings and signals", size=12, color=MUTED)
    info = _build_info()
    sub = B.p(f"{loc}{f' ({u})' if u else ''}  |  {str(per[0])[:10]} to {str(per[1])[:10]}"
              + (f"  |  every {ins['interval_minutes']:g} min" if ins.get("interval_minutes") else "")
              + (f"  |  {info}" if info else ""), size=10, color=MUTED)
    _bottom_rule(sub)
    B.footer(f"Trends, forecast and questions  |  {loc}")

    if not ins.get("available"):
        B.h1("Not available")
        B.p(ins.get("reason") or "Trends could not be calculated for this data.")
        return B.bytes()

    # summary
    B.h1("Summary")
    high = sum(1 for s in sig if str(s.get("priority", "")).lower() == "high")
    B.kv([["Source", source_name or "Current analysis"], ["Series", value_column],
          ["Period", f"{per[0]} to {per[1]}"],
          ["Data", ("Daily values" if daily else f"Readings every {ins.get('interval_minutes') or '-'} min")
           + f", {len(rows)} month(s)"],
          ["Signals", f"{len(sig)} found" + (f", {high} high priority" if high else "")],
          ["Next-day forecast", (f"{fc.get('method')}, typical error {fc.get('typical_error')}{u}"
                                 + (f" ({(fc.get('backtest') or {}).get('improvement_pct'):+g}% vs yesterday, tested on past days)"
                                    if (fc.get('backtest') or {}).get('improvement_pct') is not None else "")
                                 + f", range ±{fc.get('range_plus_minus')}{u}, {fc.get('warning_runs', 0)} early warning(s) in the last 7 days")
           if fc.get("available") else (fc.get("reason") or "Not available")],
          ["Health score", (f"{(ins.get('health') or {}).get('health_score', {}).get('average_last_3'):g}/100 over the last 3 months - "
                            f"{(ins.get('health') or {}).get('health_score', {}).get('status')}")
           if ((ins.get("health") or {}).get("health_score") or {}).get("available") else "Not available for this data"],
          ["Questions", f"{len(qa)} asked" if qa else "None asked"]])
    if series:
        B.kv([[f"Sensor {k}", f"{g.get('group') or '-'}"
               + (f" · SensorID {g['sensor_id']}" if g.get("sensor_id") and not str(g["sensor_id"]).endswith("IDs")
                  else (f" · {g['sensor_id']}" if g.get("sensor_id") else ""))
               + f" - {int(g.get('row_count') or 0):,} readings, {int(g.get('extreme_periods') or 0):,} extreme"]
              for k, g in enumerate(series, 1)])
        if len(series) > 1:
            B.p("The figures below are for all these sensors together; the chart shows each sensor in its own colour.",
                italic=True, size=9.5)
    if series_chart:
        B.image(series_chart, width_in=6.5)

    # 1 signals
    B.h1("1. Signals")
    if sig:
        tb = B.table(["Priority", "Signal", "What was found"],
                     [[str(s.get("priority", "")), str(s.get("title", "")), str(s.get("text", ""))] for s in sig],
                     [0.9, 1.8, 3.8], first_col_bold=True)
        for row, s in zip(tb.rows[1:], sig):
            _shade(row.cells[0], PRI_FILL.get(str(s.get("priority", "")).lower(), "FFFFFF"))
    else:
        B.p("No trend changes, stuck or missing data or early warnings were found.")

    # 2 monthly figures
    B.h1("2. Monthly figures")
    if rows:
        if daily:
            head = ["Month", f"Average ({u})" if u else "Average", "Stuck h", "Missing h", "Extreme %"]
            body = [[r["month"], _num(r.get("average")), _num(r.get("stuck_hours"), 1), _num(r.get("missing_hours"), 1),
                     _num(r.get("extreme_pct"), 1)] for r in rows]
            widths = [1.3, 1.4, 1.2, 1.3, 1.3]
        else:
            head = ["Month", "Daytime", "Night", "Daily swing", "Swings / day", "Stuck h", "Missing h", "Extreme %", "Vs same time %"]
            body = [[r["month"], _num(r.get("daytime")), _num(r.get("night")), _num(r.get("daily_swing")),
                     _num(r.get("swings_per_day"), 1), _num(r.get("stuck_hours"), 1), _num(r.get("missing_hours"), 1),
                     _num(r.get("extreme_pct"), 1), _num(r.get("same_time_flag_pct"), 1)] for r in rows]
            widths = [0.85, 0.7, 0.65, 0.75, 0.75, 0.65, 0.75, 0.75, 0.75]
        B.table(head, body, widths)
        png = _chart_monthly(ins, u)
        if png:
            B.image(png, width_in=6.3)
    else:
        B.p("Not enough data for monthly figures.")

    # 3 equipment health
    h = ins.get("health") or {}
    rec, cyc, tests = h.get("recovery") or {}, h.get("cycles") or {}, h.get("trend_tests") or []
    B.h1("3. Equipment health")
    if rec.get("available") or cyc.get("available") or tests:
        kv = []
        hs = h.get("health_score") or {}
        if hs.get("available"):
            kv.append(["Health score", f"{hs['average_last_3']:g}/100 over the last 3 months ({hs['status']}); {hs['current_month']}: "
                                       f"{hs['current']:g}" + (f"; main cause: {hs['main_cause']}" if hs.get("main_cause") else "")
                                       + (f"; {hs['projection']['text']}" if hs.get("projection") else "")])
        if rec.get("available"):
            kv += [["Morning recovery time", f"median {_num(rec.get('median_min'), 0)} min; last 30 days {_num(rec.get('last_30_days_median_min'), 0)} min"
                    + (f"; usually starts about {rec['typical_start']}" if rec.get("typical_start") else "")],
                   ["Recovery rate", f"median {_num(rec.get('median_rate_per_h'))}{u}/h; setback depth {_num(rec.get('median_depth'))}{u}"],
                   ["Not recovered by noon", f"{_num(rec.get('not_recovered_pct'), 1)}% of {rec.get('days')} scheduled days; "
                                             f"last 30 days {_num(rec.get('last_30_days_not_recovered_pct'), 1)}%"],
                   ["Days", f"{rec.get('heating_days', 0)} warming up in the morning, {rec.get('cooling_days', 0)} cooling down"]]
        elif rec.get("reason"):
            kv.append(["Morning recovery", rec["reason"]])
        if cyc.get("available"):
            kv.append(["Significant cycles per day", f"{_num(cyc.get('per_day_overall'), 1)} (moves of {_num(cyc.get('threshold'))}{u} or more)"])
        if kv:
            B.kv(kv)
        mrows = [r for r in rows if any(r.get(k) is not None for k in ("recovery_min", "cycles_per_day"))]
        if mrows:
            B.h2("Monthly health figures")
            B.table(["Month", "Health score", "Recovery min", f"Rate ({u}/h)" if u else "Rate per h", "Not recovered %",
                     f"Setback ({u})" if u else "Setback", "Cycles / day"],
                    [[r["month"], _num(r.get("health_score"), 0), _num(r.get("recovery_min"), 0), _num(r.get("recovery_rate")),
                      _num(r.get("not_recovered_pct"), 1), _num(r.get("setback_depth")), _num(r.get("cycles_per_day"), 1)] for r in mrows],
                    [0.9, 0.9, 0.9, 0.9, 1.0, 0.9, 0.8])
            if hs.get("available"):
                B.p("Health score: " + hs["rule"] + ". Status: " + hs.get("status_rule", "") + ".", size=8.5, color=MUTED, italic=True)
        if tests:
            B.h2("Trend tests")
            tb = B.table(["Measure", "Trend", "Per month", "p", "Outlook"],
                         [[t["measure"], t["direction"], f"{t['slope_per_month']:+g} {t.get('unit') or ''}".strip(), f"{t['p_value']:.3f}",
                           (t.get("projection") or {}).get("text", "-") if t["worsening"] else "-"] for t in tests],
                         [1.9, 0.9, 1.0, 0.6, 2.1])
            for row, t in zip(tb.rows[1:], tests):
                if t["worsening"]:
                    _shade(row.cells[1], PRI_FILL.get(str(t.get("priority", "")).lower(), "FFFFFF"))
            B.p("Mann-Kendall trend test (two-sided) and Theil-Sen slope on the full months; significant at p < 0.05. The outlook "
                "gives the month the trend line reaches 1.5 x (for a rate: 1/1.5 of) its level in the first 6 months. Monthly data "
                "has seasons, so compare a trend with the year-on-year figures.", size=8.5, color=MUTED, italic=True)
    else:
        B.p(h.get("reason") or "Equipment health needs readings during the day (hourly or more often) and at least 6 full months for the trend tests.")

    # 4 forecast
    B.h1("4. Next-day expected range and early warnings")
    if fc.get("available"):
        from app.services.forecasting import describe
        B.p(describe(fc, u) + f" Early warning = {fc.get('run_rule') or 'several readings in a row outside the range'}.")
        bt = fc.get("backtest") or {}
        if bt.get("monthly"):
            B.h2("Accuracy month by month (tested on past days)")
            B.table(["Month", f"Forecast error ({u})" if u else "Forecast error", f"Yesterday alone ({u})" if u else "Yesterday alone", "Better by"],
                    [[m["month"], _num(m["blend_error"]), _num(m["yesterday_error"]),
                      f"{100 * (1 - m['blend_error'] / m['yesterday_error']):.0f}%" if m.get("yesterday_error") else "-"] for m in bt["monthly"]],
                    [1.4, 1.6, 1.6, 1.2])
        if fc.get("horizon"):
            B.h2("Accuracy by days ahead")
            B.table(["Days ahead", f"Typical error ({u})" if u else "Typical error", f"Range ± ({u})" if u else "Range ±", "Range held"],
                    [[str(x["day"]), _num(x["typical_error"]), _num(x["range_plus_minus"]), f"{x['coverage_pct']:g}%"] for x in fc["horizon"]],
                    [1.2, 1.6, 1.6, 1.4])
        png = _chart_forecast(fc, u)
        if png:
            B.image(png, width_in=5.8)
        nxt = fc.get("next") or []
        if nxt:
            B.h2("Expected values for the next day")
            step = max(1, len(nxt) // 12)
            B.table(["Time", f"Expected ({u})" if u else "Expected", "Low", "High"],
                    [[str(n["time"]), _num(n.get("expected")), _num(n.get("low")), _num(n.get("high"))] for n in nxt[::step]],
                    [2.2, 1.4, 1.4, 1.4])
        if fc.get("week"):
            B.h2("Next 7 days")
            B.table(["Day", "From", f"Average ({u})" if u else "Average", "Low - high", f"Range ± ({u})" if u else "Range ±"],
                    [[str(w["day"]), w["from"], _num(w["average"]), f"{_num(w['low'])} - {_num(w['high'])}", _num(w["range_plus_minus"])]
                     for w in fc["week"]], [0.6, 1.7, 1.2, 1.6, 1.2])
        B.h2("Early warnings (last 7 days)")
        B.p(f"{fc.get('outside_range_last_7_days', 0)} of {fc.get('readings_last_7_days', 0)} readings were outside the range; "
            f"{fc.get('warning_runs', 0)} run(s) of {fc.get('min_run')} or more readings in a row (early warnings).")
        warns = fc.get("warnings") or []
        if warns:
            B.table(["From", "Until", "Readings", f"Largest difference ({u})" if u else "Largest difference"],
                    [[str(w.get("time", "")), str(w.get("until", "")), str(w.get("readings", "")),
                      f"{_num(w.get('difference'))} (value {_num(w.get('value'))}, expected {_num(w.get('expected'))})"]
                     for w in warns], [1.5, 1.5, 0.9, 2.6])
    else:
        B.p(fc.get("reason") or "No forecast for this data.")

    # 4 same time
    st = ins.get("same_time") or {}
    B.h1("5. Compared with the same weekday and time")
    if st.get("engine_extreme_pct") is not None:
        B.p(f"Compared with the same weekday and time over the previous 4 weeks, {st.get('flag_pct')}% of readings stand out "
            f"(robust z of 3 or more), against {st['engine_extreme_pct']}% flagged Extreme by the analysis with the selected "
            "baseline method. When the analysis flags many more, most of its flags come from the regular daily or weekly "
            "schedule rather than from real problems - the Same weekday & time baseline avoids that.")
    else:
        B.p("Not calculated for this data (needs several weeks of readings during the day).")

    # 5 questions
    if qa:
        B.h1("6. Questions and answers")
        B.p("Answers come from the calculated facts of this analysis only; numbers that are not in the facts are removed.",
            size=9.5, color=MUTED, italic=True)
        for i, x in enumerate(qa, 1):
            q = B.doc.add_paragraph()
            _run(q, f"Q{i}. ", bold=True, size=10.5)
            _run(q, str(x.get("question", "")).strip(), bold=True, size=10.5)
            for line in str(x.get("answer") or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                if line.startswith("- "):
                    B.bullet(line[2:])
                else:
                    B.p(line)
            src = str(x.get("source") or "")
            B.p(f"Answered by {x.get('model') or 'OpenAI'}" if src == "openai" else "Built-in answer", size=8.5, color=MUTED, italic=True)

    # notes
    B.h1("Notes")
    d = ins.get("definitions") or {}
    B.p((f"Daytime {d.get('daytime', '12:00-17:59')}, night {d.get('night', '23:00-06:59')}. " if not daily else "")
        + "Swings / day = changes of direction per day; stuck = unchanged value for 6 or more readings; missing = gaps longer "
        "than 3 reading intervals; Vs same time % = readings that stand out against the same weekday and time over the "
        "previous 4 weeks; recovery = minutes from 20% to 80% of the way from the night level (01:00-05:59) to the occupied "
        "level (12:00-17:59); cycles = up/down moves of at least 3 typical steps. All figures are calculated from the data; "
        "no machine-learning model is used.",
        size=9, color=MUTED)
    return B.bytes()
