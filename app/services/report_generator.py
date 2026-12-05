"""
report_generator.py

Turns a run_analysis() result into a downloadable chart (PNG) and a
written Markdown report (summary, findings, conclusions, recommendations).

Everything here is derived generically from the result table and summary
dict — nothing is hardcoded to any particular dataset. The same functions
work on any uploaded time series.
"""
from __future__ import annotations
import base64
import io
import math
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import numpy as np
import pandas as pd
from app.services import charts3d

STATE_COLORS = {
    "Extreme triggered": "#b5316b",
    "Extreme/elevated": "#b5316b",
    "Persistent": "#c9860a",
    "Confirmed/Materialized Shift": "#c0392b",
    "Persistence ends": "#7b8794",
}


# --------------------------------------------------------------------------
# Chart
# --------------------------------------------------------------------------

# Bright, clearly different colours for the sites / sensors of one chart ("All sites")
SERIES_COLORS = ["#1f6feb", "#0ca678", "#f08c00", "#d6336c", "#7048e8", "#0b7285"]


def series_blocks(table: pd.DataFrame) -> list:
    """[(start, end, label, colour)] when the table holds several sites / sensors (or one
    with a SensorID), from table.attrs["series_groups"]; else []."""
    groups = (getattr(table, "attrs", {}) or {}).get("series_groups") or []
    if not groups or sum(int(g.get("row_count") or 0) for g in groups) != len(table):
        return []
    out, at = [], 0
    for k, g in enumerate(groups):
        n = int(g.get("row_count") or 0)
        sid = g.get("sensor_id") or ""
        label = " · ".join(x for x in (g.get("group") or "", f"SensorID {sid}" if sid and not sid.endswith("IDs") else sid) if x)
        out.append((at, at + n, label or f"Series {k + 1}", g.get("color") or SERIES_COLORS[k % len(SERIES_COLORS)]))
        at += n
    return out


def _norm_name(c) -> str:
    return "".join(ch for ch in str(c).lower() if ch.isalnum())


def frame_series(df: pd.DataFrame) -> list:
    """[(label, colour, mask)] for a results frame that has Site / SensorID columns (as the
    app's results files and listing exports have): one entry per site - or per SensorID when
    there is no Site column - in the order they first appear. [] when the frame has neither.
    The label names the sensor: "La-Z-Boy Pickerington · SensorID FFEF4075-...".
    Works on any row order (the AI report sorts by time, which mixes the sites)."""
    from app.services.data_loader import ID_NAMES
    site = next((c for c in df.columns if _norm_name(c) in ("site", "sitename")), None)
    sid = next((c for c in df.columns if _norm_name(c) in ID_NAMES), None)
    key_col = site or sid
    if key_col is None or df.empty:
        return []
    keys = df[key_col].astype(str).str.strip().where(df[key_col].notna(), "")
    order = list(dict.fromkeys(k for k in keys if k))
    if not order or (key_col == sid and len(order) > len(SERIES_COLORS) * 2):
        return []                                    # a per-reading ID and no Site: nothing to split by
    out = []
    for k, key in enumerate(order):
        mask = (keys == key).to_numpy()
        label = key
        if site and sid:
            ids = df.loc[mask, sid].dropna().astype(str).str.strip().unique()
            if len(ids) == 1:
                label = f"{key} · SensorID {ids[0]}"
            elif len(ids) > 1:
                label = f"{key} · {len(ids)} sensor IDs"
        elif key_col == sid:
            label = f"SensorID {key}"
        out.append((label, SERIES_COLORS[k % len(SERIES_COLORS)], mask))
    return out


from app.services.data_loader import REFERENCE_COLOR  # noqa: E402


def reference_series(table: pd.DataFrame, value_label: str = ""):
    """(label, values, same_units) of the outside temperature drawn in bright red on the chart, or None.
    Short gaps (a few missing readings) are bridged so the line reads as a line."""
    ref = (getattr(table, "attrs", None) or {}).get("reference")
    if not ref or len(ref.get("values") or []) != len(table):
        return None
    vals = pd.to_numeric(pd.Series(ref["values"], dtype="object"), errors="coerce").astype(float)
    if vals.notna().sum() < 2:
        return None
    blocks = series_blocks(table)
    if blocks:
        for a, b, _, _ in blocks:
            vals.iloc[a:b] = vals.iloc[a:b].interpolate(limit=8, limit_area="inside").to_numpy()
    else:
        vals = vals.interpolate(limit=8, limit_area="inside")
    unit = lambda s: (str(s).rsplit("[", 1)[1].rstrip("]").strip().lower() if "[" in str(s) else "")  # noqa: E731
    same = not unit(ref["label"]) or not unit(value_label) or unit(ref["label"]) == unit(value_label)
    label = str(ref["label"]).strip()
    return label, vals.to_numpy(float), same


REF_STYLES = ["-", "--", ":", "-."]         # one red line per site: solid, dashed, dotted ...


def frame_reference(df: pd.DataFrame) -> str | None:
    """The outside temperature column of a results frame (the app writes it next to the readings)."""
    from app.services.data_loader import is_reference_name
    for c in df.columns:
        if is_reference_name(c) and pd.to_numeric(df[c], errors="coerce").notna().sum() >= 2:
            return c
    return None


def same_units(ref_label: str, units: str) -> bool:
    """Outside temperature drawn on the value's own scale unless its unit plainly differs."""
    ru = str(ref_label).rsplit("[", 1)[1].rstrip("]").strip().lower() if "[" in str(ref_label) else ""
    u = str(units or "").strip().lower().replace("°", "").replace("deg", "")
    if not ru or not u:
        return True
    return ru in u or u in ru or (ru.startswith("f") and u.startswith("f")) or (ru.startswith("c") and u.startswith("c"))


def reference_traces(df: pd.DataFrame, x) -> tuple:
    """(column, [(label, xs, ys, linestyle)]): the outside temperature of each site / sensor of a
    results frame, in time order, a few missing readings bridged; (None, []) when there is none."""
    ref = frame_reference(df)
    if not ref:
        return None, []
    vals = pd.to_numeric(df[ref], errors="coerce").to_numpy(float)
    xa = np.asarray(x)
    series = frame_series(df) or [("", None, np.ones(len(df), dtype=bool))]
    out = []
    for k, (label, _, m) in enumerate(series):
        xi, vi = xa[m], vals[m]
        o = np.argsort(xi, kind="stable")
        xi, vi = xi[o], pd.Series(vi[o]).interpolate(limit=8, limit_area="inside").to_numpy(float)
        if np.isfinite(vi).sum() < 2:
            continue
        name = ref + (f" - {label.split(' · ')[0]}" if len(series) > 1 and label else "")
        out.append((name, xi, vi, REF_STYLES[k % len(REF_STYLES)]))
    return ref, out


def _unit_text(label: str) -> str:
    u = str(label).rsplit("[", 1)[1].rstrip("]").strip() if "[" in str(label) else ""
    return {"fahrenheit": "°F", "celsius": "°C"}.get(u.lower(), u)


def short_series_names(labels: list) -> list:
    """Site names for legends and notes; the start of the SensorID is added where two series share a site."""
    sites = [str(x).split(" · ")[0] for x in labels]
    out = []
    for lab, site in zip(labels, sites):
        sid = str(lab).split("SensorID ", 1)[1] if "SensorID " in str(lab) else ""
        out.append(f"{site} ({sid[:8]})" if sites.count(site) > 1 and sid else site)
    return out


def outside_gap_stats(table: pd.DataFrame, value_label: str = "") -> list:
    """Gap between the outside temperature and the measured value (outside − value) for each
    site / sensor of an analysis table: [{label, readings, mean_gap, max_gap, max_time, min_gap,
    min_time, outside_warmer_pct, outside_mean, value_mean, unit}] - [] when there is no outside temperature."""
    ref = reference_series(table, value_label)
    if not ref:
        return []
    raw = (table.attrs.get("reference") or {}).get("values") or []
    o = pd.to_numeric(pd.Series(raw, dtype="object"), errors="coerce").astype(float).to_numpy()   # measured only
    v = pd.to_numeric(table["Value"], errors="coerce").to_numpy(float)
    t = pd.to_datetime(table["Timestamp"], errors="coerce")
    out = []
    blocks = series_blocks(table) or [(0, len(table), value_label or "Value", "")]
    for (a, b, _, _), label in zip(blocks, short_series_names([x[2] for x in blocks])):
        ob, vb, tb = o[a:b], v[a:b], t.iloc[a:b]
        m = np.isfinite(ob) & np.isfinite(vb)
        if m.sum() < 2:
            continue
        g = ob[m] - vb[m]
        tm = tb[m].reset_index(drop=True)
        i_max, i_min = int(np.argmax(g)), int(np.argmin(g))
        out.append({"label": label, "readings": int(m.sum()),
                    "mean_gap": round(float(g.mean()), 2), "max_gap": round(float(g[i_max]), 2),
                    "max_time": str(tm.iloc[i_max])[:16], "min_gap": round(float(g[i_min]), 2),
                    "min_time": str(tm.iloc[i_min])[:16], "outside_warmer_pct": round(100 * float((g > 0).mean()), 1),
                    "outside_mean": round(float(ob[m].mean()), 2), "value_mean": round(float(vb[m].mean()), 2),
                    "correlation": round(float(np.corrcoef(ob[m], vb[m])[0, 1]), 2) if m.sum() >= 24 and np.std(ob[m]) > 0 and np.std(vb[m]) > 0 else None,
                    "unit": _unit_text(value_label)})
    return out


def gap_note(stats: list) -> str:
    """One line per site for a chart: "Jensen Beach: outside − value  avg +8.3 °F, max +14.9 °F, min −1.2 °F"."""
    return "\n".join(f"{x['label']}: outside − value  avg {x['mean_gap']:+.1f} {x['unit']}, "
                     f"max {x['max_gap']:+.1f}, min {x['min_gap']:+.1f}  ({x['readings']:,} readings with outside temperature)"
                     for x in stats)


def render_chart_png(table: pd.DataFrame, value_label: str, ext_params) -> bytes:
    """Renders the value series with upper/lower bands and state-colored
    points, matching the style used in the manual analysis report. Returns
    raw PNG bytes."""
    if charts3d.enabled():
        _png3d = charts3d.run('render_chart_png', charts3d.analysis_chart, table, value_label, ext_params)
        if _png3d:
            return _png3d
    t = table.copy()
    t["Timestamp"] = pd.to_datetime(t["Timestamp"], errors="coerce")
    is_datetime = t["Timestamp"].notna().any()
    x = t["Timestamp"] if is_datetime else range(len(t))

    fig, ax = plt.subplots(figsize=(12, 5.5), dpi=150)
    fig.patch.set_facecolor("#FCFCFA")
    ax.set_facecolor("#FCFCFA")

    blocks = series_blocks(table) or [(0, len(t), value_label, "#2f6fed")]
    xs = pd.Series(list(x)) if not is_datetime else t["Timestamp"]
    has_band = "UpperLimit" in t.columns and t["UpperLimit"].notna().any()
    for k, (a, b, label, color) in enumerate(blocks):      # one line (and band) per site / sensor
        bx, bt = xs.iloc[a:b], t.iloc[a:b]
        ax.plot(bx, bt["Value"], color=color, linewidth=1.5 if len(blocks) == 1 else 1.2, label=label, zorder=3)
        if has_band:
            ax.plot(bx, bt["UpperLimit"], color="#c0392b", linewidth=1, linestyle="--", alpha=0.5,
                    label="Upper/Lower limit" if k == 0 else None)
            ax.plot(bx, bt["LowerLimit"], color="#c0392b", linewidth=1, linestyle="--", alpha=0.5)
            ax.fill_between(bx, bt["LowerLimit"], bt["UpperLimit"], color=color if len(blocks) > 1 else "#c0392b",
                            alpha=0.06 if len(blocks) > 1 else 0.04)

    ref = reference_series(table, value_label)
    ref_ax = None
    if ref:                                                  # outside temperature, bright red
        rlabel, rvals, same = ref
        ref_ax = ax if same else ax.twinx()
        names = short_series_names([x[2] for x in blocks])
        for k, (a, b, _, _) in enumerate(blocks):            # one line per site / sensor: no jump back in time
            seg = xs.iloc[a:b] if hasattr(xs, "iloc") else list(xs)[a:b]
            ref_ax.plot(seg, rvals[a:b], color=REFERENCE_COLOR, linewidth=1.7, ls=REF_STYLES[k % len(REF_STYLES)],
                        label="Outside temp" + (f" - {names[k]}" if len(blocks) > 1 else f" ({rlabel})"), zorder=5)
        if same:                                             # the gap between outside and the value, pale red
            vv = pd.to_numeric(t["Value"], errors="coerce").to_numpy(float)
            ok = np.isfinite(rvals) & np.isfinite(vv)
            if ok.any():
                for k, (a, b, _, _) in enumerate(blocks):
                    ax.fill_between(xs.iloc[a:b] if hasattr(xs, "iloc") else list(xs)[a:b], vv[a:b], rvals[a:b],
                                    where=ok[a:b], color=REFERENCE_COLOR, alpha=0.10, linewidth=0, zorder=2,
                                    label="Gap: outside − value" if k == 0 else None)
            note = gap_note(outside_gap_stats(table, value_label))
            if note:
                ax.text(0.995, 0.02, note, transform=ax.transAxes, ha="right", va="bottom", fontsize=7.5,
                        color="#7a1010", bbox=dict(boxstyle="round,pad=0.35", fc="white", ec="#f3b3b3", alpha=0.92), zorder=6)
        if not same:
            ref_ax.set_ylabel(rlabel, fontsize=10, color=REFERENCE_COLOR)
            ref_ax.tick_params(axis="y", colors=REFERENCE_COLOR)

    plotted = set()
    for state, color in STATE_COLORS.items():
        sub = t[t["State"] == state]
        if sub.empty:
            continue
        label = state if state not in plotted else None
        sx = sub["Timestamp"] if is_datetime else sub.index
        ax.scatter(sx, sub["Value"], color=color, s=28, zorder=4, label=label,
                   edgecolor="white", linewidth=0.5)
        plotted.add(state)

    if is_datetime:
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        fig.autofmt_xdate(rotation=40)

    ax.set_ylabel(value_label, fontsize=11)
    ax.set_title(
        f"Extreme / Persistence Detection ({ext_params.baseline_method}, "
        f"W={ext_params.window}, K\u2091={ext_params.k_e}, K\u209a={ext_params.k_p}, N\u2098={ext_params.n_m})",
        fontsize=12, fontweight="bold", color="#16232e", pad=12,
    )
    ax.grid(True, color="#e5eaf0", linewidth=0.7)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    if plotted or "UpperLimit" in t.columns or ref:
        h, lab = ax.get_legend_handles_labels()
        if ref_ax is not None and ref_ax is not ax:
            h2, l2 = ref_ax.get_legend_handles_labels()
            h, lab = h + h2, lab + l2
        ax.legend(h, lab, loc="upper left", fontsize=8.5, framealpha=0.9, ncol=2)

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.read()


def chart_png_base64(table: pd.DataFrame, value_label: str, ext_params) -> str:
    png_bytes = render_chart_png(table, value_label, ext_params)
    return base64.b64encode(png_bytes).decode("ascii")


# --------------------------------------------------------------------------
# Findings (generic, rule-based — derived from whatever the result contains)
# --------------------------------------------------------------------------

def _fmt_ts(ts) -> str:
    """Formats a timestamp for display, dropping the time component when
    it's midnight (i.e. the data is date-only granularity) so findings
    don't read '2026-07-13 00:00:00' for daily data."""
    if ts is None:
        return "?"
    s = str(ts)
    if s.endswith(" 00:00:00"):
        return s[: -len(" 00:00:00")]
    return s


def _longest_run(table: pd.DataFrame, state_set: set) -> tuple:
    """Returns (max_length, start_ts, end_ts) of the longest consecutive
    run where State is in state_set (the first one when several are equally long)."""
    if not len(table):
        return 0, None, None
    hit = table["State"].isin(state_set).to_numpy()
    if not hit.any():
        return 0, None, None
    # run boundaries: starts where hit goes 0->1, ends where it goes 1->0
    padded = np.r_[False, hit, False].astype(np.int8)
    d = np.diff(padded)
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1) - 1
    lengths = ends - starts + 1
    k = int(np.argmax(lengths))                 # first longest run
    ts = table["Timestamp"]
    return int(lengths[k]), ts.iloc[starts[k]], ts.iloc[ends[k]]


def _max_gap_finding(ext_params, summary: dict) -> str:
    """One sentence for Findings on what Max time gap did to the data."""
    gap = float(getattr(ext_params, "max_gap_minutes", 0) or 0)
    if gap <= 0:
        return "Max time gap is off: every reading in the file was used in the calculations."
    note = (summary or {}).get("max_gap_note") or ""
    if note:
        return note.replace("Max time gap not applied:", f"Max time gap ({gap:g} min) was not applied:") \
               + " Every reading in the file was used."
    removed = int((summary or {}).get("skipped_readings") or 0)
    used = int((summary or {}).get("row_count") or 0)
    total = int((summary or {}).get("readings_in_file") or used + removed)
    if removed == 0:
        return (f"Max time gap ({gap:g} min): no reading came more than {gap:g} min after the previous one, "
                f"so all {total:,} readings were used.")
    pct = removed / total * 100 if total else 0
    return (f"Max time gap ({gap:g} min): {removed:,} reading(s) ({pct:.2f}%) came more than {gap:g} min after "
            f"the previous reading and were removed from all calculations and results; "
            f"the analysis used {used:,} of {total:,} readings.")


def generate_findings(table: pd.DataFrame, summary: dict, ext_params, chg_params) -> list:
    findings = []
    n = summary["row_count"]

    # Data basis: Max time gap
    gap_finding = _max_gap_finding(ext_params, summary)
    if gap_finding:
        findings.append(gap_finding)

    # Extreme channel
    ext_pct = (summary["extreme_periods"] / n * 100) if n else 0
    max_z = summary.get("max_abs_zscore")
    if max_z is not None and not math.isnan(max_z):
        findings.append(
            f"{summary['extreme_periods']} of {n} periods ({ext_pct:.1f}%) were flagged Extreme "
            f"under the {summary['baseline_method']} method; peak |Z| observed was {max_z:.2f}."
        )
    else:
        findings.append(
            f"{summary['extreme_periods']} of {n} periods ({ext_pct:.1f}%) were flagged Extreme. "
            f"A peak Z-score could not be computed — the data may be constant or too short for "
            f"the chosen window (no variability within the baseline)."
        )

    # Persistence channel
    persistent_len, p_start, p_end = _longest_run(table, {"Persistent", "Confirmed/Materialized Shift"})
    if persistent_len > 0:
        findings.append(
            f"The longest sustained deviation lasted {persistent_len} consecutive periods "
            f"({_fmt_ts(p_start)} to {_fmt_ts(p_end)})."
        )

    if summary["confirmed_shift_periods"] > 0:
        findings.append(
            f"{summary['confirmed_shift_periods']} period(s) reached Confirmed/Materialized Shift "
            f"status — a sustained deviation of at least N_M={ext_params.n_m} periods with mean "
            f"|Z| \u2265 K_M={ext_params.k_m}."
        )
    elif summary["persistent_periods"] > 0:
        findings.append(
            f"No period reached Confirmed/Materialized Shift status, though "
            f"{summary['persistent_periods']} period(s) reached Persistent "
            f"(\u2265 N_P={ext_params.n_p} periods). The longest run "
            f"({persistent_len} periods) fell short of N_M={ext_params.n_m}."
        )
    else:
        findings.append(
            "No sustained deviations were detected — any Extreme periods present were isolated, "
            "single-period events."
        )

    # Change / ROC channel
    if summary["abnormal_change_periods"] > 0:
        findings.append(
            f"{summary['abnormal_change_periods']} abnormal rate-of-change period(s) detected; "
            f"{summary['material_change_periods']} of those recurred often enough within the "
            f"trailing {chg_params.frequency_window}-period window to be classified Material Change."
        )
    else:
        findings.append("No abnormal rate-of-change periods were detected.")

    # Materiality
    if summary["material_extreme_periods"] > 0:
        top_row = table.loc[table["MaterialityScore"].idxmax()] if "MaterialityScore" in table.columns and table["MaterialityScore"].notna().any() else None
        if top_row is not None:
            findings.append(
                f"{summary['material_extreme_periods']} period(s) were flagged Material Extreme "
                f"(magnitude and duration criteria both met); the highest MaterialityScore was "
                f"{top_row['MaterialityScore']:.2f} at {_fmt_ts(top_row['Timestamp'])}."
            )
    else:
        findings.append("No periods met both the magnitude and duration criteria for Material Extreme status.")

    return findings


# --------------------------------------------------------------------------
# Recommendations (generic, rule-based)
# --------------------------------------------------------------------------

def generate_recommendations(summary: dict, ext_params, chg_params) -> list:
    recs = []
    n = max(summary["row_count"], 1)
    ext_pct = summary["extreme_periods"] / n * 100

    if summary["confirmed_shift_periods"] == 0 and summary["persistent_periods"] > 0:
        recs.append(
            "No period reached Confirmed/Materialized Shift under the current settings, but "
            "sustained deviations were present. Consider widening `Window` and/or lowering `N_M` "
            "or `K_M`, then re-run to see whether the persistence resolves before or after "
            "confirmation — a wider window will make the baseline lag longer, keeping Z elevated "
            "further into any sustained event."
        )

    if ext_pct > 15:
        recs.append(
            f"{ext_pct:.1f}% of periods were flagged Extreme, which is a high proportion. "
            f"Consider raising `K_E` or widening `Window` — the current thresholds may be "
            f"flagging normal variability rather than genuine anomalies."
        )
    elif ext_pct == 0:
        recs.append(
            "No periods were flagged Extreme at all. If deviations were expected in this data, "
            "consider lowering `K_E` or narrowing `Window` so the baseline responds faster to "
            "local changes."
        )

    if summary["abnormal_change_periods"] > 0 and summary["material_change_periods"] == 0:
        recs.append(
            "Abnormal rate-of-change periods were detected but none recurred often enough to be "
            "classified Material Change. If isolated large jumps should still be actionable, "
            "consider lowering `frequency_min_count`."
        )

    recs.append(
        "Run this same dataset at two or more `Window` settings before trusting a single "
        "configuration's Confirmed/Materialized Shift count — this framework is sensitive to "
        "window width by design, and a single run can under- or over-report materiality."
    )
    recs.append(
        "Treat an unexpected Confirmed/Materialized Shift as a prompt to inspect the underlying "
        "data rather than assuming the flag is a false positive — a wider window can surface real, "
        "if unplanned, sustained structure in the data."
    )

    return recs


# --------------------------------------------------------------------------
# Full report assembly
# --------------------------------------------------------------------------

def _max_gap_text(ext_params, summary: dict) -> str:
    """Max time gap for the Configuration table: the setting and what it did."""
    gap = float(getattr(ext_params, "max_gap_minutes", 0) or 0)
    if gap <= 0:
        return "off - all readings used"
    note = (summary or {}).get("max_gap_note") or ""
    if note:
        return f"{gap:g} min - " + note.replace("Max time gap not applied: ", "not applied: ")
    n = int((summary or {}).get("skipped_readings") or 0)
    return (f"{gap:g} min - {n:,} reading(s) after a longer gap removed from all calculations"
            if n else f"{gap:g} min - no gap was longer, all readings used")


def generate_markdown_report(table: pd.DataFrame, summary: dict, ext_params, chg_params,
                              value_column: str, source_filename: str = "") -> str:
    findings = generate_findings(table, summary, ext_params, chg_params)
    recommendations = generate_recommendations(summary, ext_params, chg_params)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    lines = []
    lines.append(f"# Results Analysis: {value_column}")
    if source_filename:
        lines.append(f"### Source: `{source_filename}`")
    lines.append(f"*Generated {generated_at} by Extreme & Change Analytics Lab*")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 1. Configuration")
    lines.append("")
    lines.append("| Parameter | Value |")
    lines.append("|---|---|")
    lines.append(f"| Baseline method | {ext_params.baseline_method} |")
    lines.append(f"| Window (W) | {ext_params.window} |")
    lines.append(f"| K_E / K_P | {ext_params.k_e} / {ext_params.k_p} |")
    lines.append(f"| N_P / N_M | {ext_params.n_p} / {ext_params.n_m} |")
    lines.append(f"| K_M | {ext_params.k_m} |")
    lines.append(f"| ROC window / baseline window | {chg_params.roc_window} / {chg_params.roc_baseline_window} |")
    lines.append(f"| ROC_K | {chg_params.roc_k} |")
    lines.append(f"| Max time gap | {_max_gap_text(ext_params, summary)} |")
    lines.append("")
    lines.append("![Time series with detection overlay](chart.png)")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. Summary Statistics")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("|---|---|")
    for k, v in summary.items():
        if k == "max_gap_note":          # shown with Max time gap in the Configuration table
            continue
        label = k.replace("_", " ").title()
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):   # series / groups: one line each
            v = "<br>".join(" · ".join(str(x) for x in (g.get("group"), g.get("sensor_id") and f"SensorID {g['sensor_id']}") if x)
                            + f" ({int(g.get('row_count') or 0):,} readings, {int(g.get('extreme_periods') or 0):,} extreme)"
                            for g in v)
        lines.append(f"| {label} | {v} |")
    lines.append("")
    lines.append("---")
    lines.append("")
    gaps = outside_gap_stats(table, value_column)
    if gaps:
        ref_name = (table.attrs.get("reference") or {}).get("label", "Outside temperature")
        lines.append(f"## 2b. Outside temperature ({ref_name})")
        lines.append("")
        lines.append("Gap = outside temperature − measured value, over the readings that have an outside temperature.")
        lines.append("")
        lines.append("| Site / sensor | Readings with outside temp | Outside avg | Value avg | Avg gap | Largest gap (when) | Smallest gap (when) | Outside warmer |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for x in gaps:
            u = x["unit"]
            lines.append(f"| {x['label']} | {x['readings']:,} | {x['outside_mean']:.1f} {u} | {x['value_mean']:.1f} {u} | "
                         f"{x['mean_gap']:+.1f} {u} | {x['max_gap']:+.1f} {u} ({x['max_time']}) | "
                         f"{x['min_gap']:+.1f} {u} ({x['min_time']}) | {x['outside_warmer_pct']:.0f}% of the time |")
        lines.append("")
        for x in gaps:
            r = x.get("correlation")
            if r is None:
                continue
            strength = "weakly" if abs(r) < 0.4 else "moderately" if abs(r) < 0.7 else "closely"
            how = ("hardly follows" if abs(r) < 0.2 else f"{strength} follows" if r > 0
                   else f"{strength} moves against")          # falls as it gets warmer outside
            lines.append(f"- {x['label']}: the value {how} the outside temperature (correlation {r:+.2f})"
                         + (" - it looks driven by its schedule or setpoint rather than the weather; a hypothesis to check, "
                            "not a conclusion." if abs(r) < 0.2 else "."))
        if len(gaps) < len(series_blocks(table) or [0]):
            lines.append("- Sites without an outside temperature in the file are not included.")
        lines.append("")
        lines.append("---")
        lines.append("")
    lines.append("## 3. Findings")
    lines.append("")
    for f in findings:
        lines.append(f"- {f}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Recommendations")
    lines.append("")
    for r in recommendations:
        lines.append(f"- {r}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(
        "*This report was generated automatically from the same analysis engine "
        "(`app/services/extreme_change_engine.py`) used elsewhere in this application.*"
    )

    return "\n".join(lines)
