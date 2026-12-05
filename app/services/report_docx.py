"""
report_docx.py - builds the Word (.docx) results report.

Layout matches the approved report: title block, Summary, source table,
1. normal behaviour (+ charts), 2. Extremes (one table per abnormality in the
Titanium format), 3. Changes, 4. Volatility, 5. why the engine flagged,
6. Recommendations, 7. Market review, Limitations, About this report.
All tables are filled from the computed facts.
"""
from __future__ import annotations

import io
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from app.services import charts3d
import pandas as pd  # noqa: E402
from docx import Document  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.oxml import OxmlElement  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Inches, Pt, RGBColor  # noqa: E402

GRAPHITE = RGBColor(0x1F, 0x2A, 0x33)
MUTED = RGBColor(0x5D, 0x69, 0x75)
BLUE_HEX, LINE_HEX = "2F6FED", "D5DBE1"


# ------------------------------------------------------------------ low-level helpers
def _shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


def _borders(table):
    tblPr = table._tbl.tblPr
    b = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single"); e.set(qn("w:sz"), "4"); e.set(qn("w:color"), LINE_HEX)
        b.append(e)
    tblPr.append(b)


def _bottom_rule(paragraph, color=BLUE_HEX, size=12):
    pPr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bot = OxmlElement("w:bottom")
    bot.set(qn("w:val"), "single"); bot.set(qn("w:sz"), str(size)); bot.set(qn("w:space"), "6"); bot.set(qn("w:color"), color)
    bdr.append(bot); pPr.append(bdr)


def _run(p, text, bold=False, size=10.5, color=None, italic=False):
    r = p.add_run(text)
    r.bold, r.italic = bold, italic
    r.font.size = Pt(size)
    if color is not None:
        r.font.color.rgb = color
    return r


class Builder:
    def __init__(self):
        self.doc = Document()
        sec = self.doc.sections[0]
        sec.page_width, sec.page_height = Inches(8.5), Inches(11)
        sec.left_margin = sec.right_margin = Inches(1)
        sec.top_margin = sec.bottom_margin = Inches(0.875)
        st = self.doc.styles["Normal"]
        st.font.name = "Calibri"; st.font.size = Pt(10.5)
        st.paragraph_format.space_after = Pt(6)
        for name, size in (("Heading 1", 15), ("Heading 2", 12)):
            h = self.doc.styles[name]
            h.font.name = "Calibri"; h.font.size = Pt(size); h.font.bold = True; h.font.color.rgb = GRAPHITE
            h.paragraph_format.space_before = Pt(14 if size > 12 else 10); h.paragraph_format.space_after = Pt(6)
        self.n_ops = 0

    def p(self, text="", bold_lead=None, size=10.5, color=None, italic=False):
        para = self.doc.add_paragraph()
        if bold_lead:
            _run(para, bold_lead, bold=True, size=size)
        if text:
            _run(para, text, size=size, color=color, italic=italic)
        return para

    def h1(self, t): self.doc.add_heading(t, level=1)
    def h2(self, t): self.doc.add_heading(t, level=2)

    def bullet(self, text, bold_lead=None):
        para = self.doc.add_paragraph(style="List Bullet")
        para.paragraph_format.space_after = Pt(3)
        if bold_lead:
            _run(para, bold_lead, bold=True)
        _run(para, text)

    def numbered(self, title, text, num_id=None):
        para = self.doc.add_paragraph(style="List Number")
        para.paragraph_format.space_after = Pt(4)
        _run(para, title.rstrip(".") + ". ", bold=True)
        _run(para, text)
        if num_id is not None:  # belongs to a restarted list
            numPr = para._p.get_or_add_pPr().get_or_add_numPr()
            numPr.get_or_add_ilvl().val = 0
            numPr.get_or_add_numId().val = num_id
        return para

    def new_numbered_list(self) -> int:
        """Returns a numbering id for a second list that starts again at 1."""
        numbering = self.doc.part.numbering_part.numbering_definitions._numbering
        style_num_id = self.doc.styles["List Number"].element.pPr.numPr.numId.val
        abstract_id = numbering.num_having_numId(style_num_id).abstractNumId.val
        num = numbering.add_num(abstract_id)
        num.add_lvlOverride(ilvl=0).add_startOverride(1)
        return num.numId

    def table(self, head, rows, widths, first_col_bold=False):
        n = len(widths)
        t = self.doc.add_table(rows=0, cols=n)
        _borders(t)
        t.autofit = False
        if head:
            cells = t.add_row().cells
            for i, h in enumerate(head):
                cells[i].text = ""
                _run(cells[i].paragraphs[0], str(h), bold=True, size=9.5, color=GRAPHITE)
                _shade(cells[i], "EDF0F3")
        for row in rows:
            cells = t.add_row().cells
            for i, val in enumerate(row):
                cells[i].text = ""
                bold = first_col_bold and i == 0
                _run(cells[i].paragraphs[0], "" if val is None else str(val), bold=bold, size=9.5, color=GRAPHITE)
                if bold:
                    _shade(cells[i], "F6F8F9")
        for row in t.rows:
            trPr = row._tr.get_or_add_trPr()
            cant = OxmlElement("w:cantSplit"); trPr.append(cant)
            for i, w in enumerate(widths):
                row.cells[i].width = Inches(w)
                for para in row.cells[i].paragraphs:
                    para.paragraph_format.keep_with_next = True
                    para.paragraph_format.space_after = Pt(0)
        self.doc.add_paragraph().paragraph_format.space_after = Pt(2)
        return t

    def kv(self, rows):
        return self.table(None, rows, [1.8, 4.7], first_col_bold=True)

    def image(self, png: bytes, width_in=6.2, caption=None):
        para = self.doc.add_paragraph(); para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        para.add_run().add_picture(io.BytesIO(png), width=Inches(width_in))
        if caption:
            self.p(caption, size=9, color=MUTED, italic=True)

    def footer(self, text):
        para = self.doc.sections[0].footer.paragraphs[0]
        _run(para, text + "    Page ", size=8, color=MUTED)
        r = para.add_run()
        for tag, attr in (("w:fldChar", "begin"), ("w:instrText", None), ("w:fldChar", "end")):
            el = OxmlElement(tag)
            if attr:
                el.set(qn("w:fldCharType"), attr)
            else:
                el.set(qn("xml:space"), "preserve"); el.text = "PAGE"
            r._r.append(el)
        r.font.size = Pt(8); r.font.color.rgb = MUTED

    def bytes(self) -> bytes:
        buf = io.BytesIO(); self.doc.save(buf); return buf.getvalue()


# ------------------------------------------------------------------ charts
def _chart_daily(f, units) -> bytes:
    if charts3d.enabled():
        _png3d = charts3d.run('_chart_daily', charts3d.daily_cycle, f, units)
        if _png3d:
            return _png3d
    hourly = pd.DataFrame(f["daily_cycle"]["hourly"])
    fig, ax = plt.subplots(figsize=(10, 2.8), dpi=170)
    ax.plot(hourly["hour"], hourly["typical"], color="#2f6fed", lw=1.6, marker="o", ms=3, label="Typical (median)")
    out = f.get("outside_temperature") or {}
    if out.get("hourly"):                                # outside temperature by hour, bright red
        from app.services.data_loader import REFERENCE_COLOR
        from app.services.report_generator import same_units
        oh = pd.DataFrame(out["hourly"])
        oax = ax if same_units(out["column"], units) else ax.twinx()
        oax.plot(oh["hour"], oh["typical"], color=REFERENCE_COLOR, lw=1.6, marker="o", ms=3,
                 label=f"{out['column']} (median)")
        if oax is not ax:
            h1, l1 = ax.get_legend_handles_labels(); h2, l2 = oax.get_legend_handles_labels()
            ax.legend(h1 + h2, l1 + l2, fontsize=7, frameon=False, loc="best")
    ax.set_xticks(range(0, 24, 2)); ax.set_xlabel("Hour of day"); ax.set_ylabel(units or "Value")
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    ax.grid(axis="y", color="#e6eaee", lw=0.6); ax.legend(fontsize=7, frameon=False, loc="best")
    ax.set_title("Typical daily cycle", fontsize=10, loc="left", color="#1f2a33")
    plt.tight_layout(); buf = io.BytesIO(); plt.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()


def _chart_overview(d: pd.DataFrame, f, units) -> bytes:
    if charts3d.enabled():
        _png3d = charts3d.run('_chart_overview', charts3d.period_overview, d, f, units)
        if _png3d:
            return _png3d
    prof = {h["hour"]: h["typical"] for h in f["daily_cycle"]["hourly"]}
    fig, ax = plt.subplots(figsize=(10, 3.6), dpi=170)
    for a in f["abnormalities"]:
        ax.axvspan(pd.Timestamp(a["start"]), pd.Timestamp(a["end"]), color="#fdf1de", zorder=0)
    for g in f["data_gaps"]:
        ax.axvspan(pd.Timestamp(g["start"]), pd.Timestamp(g["end"]), color="#e6eaee", zorder=0)
    seg = (d["Timestamp"].diff().dt.total_seconds() / 60 > max(60, 4 * f["interval_minutes"])).cumsum()
    for k, s in d.groupby(seg):
        ax.plot(s["Timestamp"], s["Value"], color="#2f6fed", lw=0.8, label="Measured" if k == 0 else None)
    ax.plot(d["Timestamp"], d["Timestamp"].dt.hour.map(prof), color="#8a96a3", lw=0.7, ls="--", label="Typical for hour of day")
    from app.services.data_loader import REFERENCE_COLOR
    from app.services.report_generator import reference_traces, same_units
    ref, traces = reference_traces(d, d["Timestamp"].to_numpy())
    oax = ax if not traces or same_units(ref, units) else ax.twinx()
    for name, xs, ys, ls in traces:                      # outside temperature, bright red
        oax.plot(xs, ys, color=REFERENCE_COLOR, lw=1.0, ls=ls, label=name)
    from matplotlib.patches import Patch
    handles, labels = ax.get_legend_handles_labels()
    if oax is not ax:
        h2, l2 = oax.get_legend_handles_labels(); handles += h2; labels += l2
    if f["abnormalities"]:
        handles.append(Patch(color="#fdf1de")); labels.append("Abnormality")
    if f["data_gaps"]:
        handles.append(Patch(color="#e6eaee")); labels.append("Data gap")
    ax.legend(handles, labels, loc="lower left", fontsize=7, ncol=4, frameon=False)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    ax.set_ylabel(units or "Value")
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    ax.grid(axis="y", color="#e6eaee", lw=0.6)
    ax.set_title(f"{f['location']}: {f['period_start'][:10]} to {f['period_end'][:10]}", fontsize=10, loc="left", color="#1f2a33")
    plt.tight_layout(); buf = io.BytesIO(); plt.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()


# ------------------------------------------------------------------ trends
def _trends_section(B, f: dict, c: dict, u: str) -> None:
    """5. Trends, forecast and early warnings (trend_insights.py; wording from the AI or built-in)."""
    t = f.get("trends") or {}
    B.h1("5. Trends, forecast and early warnings")
    if not t.get("available"):
        B.p(t.get("reason") or "Trends were not calculated for this report.")
        return
    bullets = c.get("trends") or [x["text"] for x in t.get("signals", [])]
    if bullets:
        for b in bullets:
            B.bullet(b)
    else:
        B.p("No trend changes, stuck or missing data or early warnings were found.")
    rows = t.get("monthly") or []
    if rows:
        B.h2("Monthly figures")
        daily = t.get("daily_data")
        num = lambda v, n=2: "-" if v is None else (f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.{n}f}")
        if daily:
            head = ["Month", f"Average ({u})" if u else "Average", "Stuck h", "Missing h", "Extreme %"]
            body = [[r["month"], num(r.get("average")), num(r.get("stuck_hours"), 1), num(r.get("missing_hours"), 1),
                     num(r.get("extreme_pct"), 1)] for r in rows]
            widths = [1.3, 1.4, 1.2, 1.3, 1.3]
        else:
            head = ["Month", "Daytime", "Night", "Daily swing", "Swings / day", "Stuck h", "Missing h", "Extreme %"]
            body = [[r["month"], num(r.get("daytime")), num(r.get("night")), num(r.get("daily_swing")),
                     num(r.get("swings_per_day"), 1), num(r.get("stuck_hours"), 1), num(r.get("missing_hours"), 1),
                     num(r.get("extreme_pct"), 1)] for r in rows]
            widths = [0.95, 0.75, 0.7, 0.85, 0.85, 0.75, 0.85, 0.8]
        B.table(head, body, widths)
        d = t.get("definitions", {})
        B.p((f"Daytime {d.get('daytime')}, night {d.get('night')}; " if not daily else "")
            + "swings / day = changes of direction per day; stuck = unchanged value for 6+ readings; "
            "missing = gaps longer than 3 reading intervals.", size=8.5, color=MUTED, italic=True)
    fc = t.get("forecast") or {}
    if fc.get("available"):
        B.h2("Next-day expected range")
        from app.services.forecasting import describe
        B.p(describe(fc, u) + f" Readings outside the range for {fc['min_run']} or more in a row are early warnings: "
            f"{fc['warning_runs']} in the last 7 days.")
        nxt = fc.get("next") or []
        if nxt:
            step = max(1, len(nxt) // 8)
            B.table(["Time", f"Expected ({u})" if u else "Expected", "Low", "High"],
                    [[n["time"], str(n["expected"]), str(n["low"]), str(n["high"])] for n in nxt[::step]], [2.2, 1.4, 1.4, 1.4])
    rec = (t.get("health") or {}).get("recovery") or {}
    hs = (t.get("health") or {}).get("health_score") or {}
    if rec.get("available") or hs.get("available"):
        B.h2("Equipment health")
    if hs.get("available"):
        B.p(f"Health score {hs['average_last_3']:g}/100 over the last 3 months against the same months a year earlier "
            f"({hs['status']})" + (f"; main cause: {hs['main_cause']}" if hs.get("main_cause") else "")
            + (f"; {hs['projection']['text']}" if hs.get("projection") else "") + ".")
    if rec.get("available"):
        B.p(f"Morning recovery takes a median {rec.get('median_min')} min ({rec.get('last_30_days_median_min')} min in the last 30 days), "
            f"at {rec.get('median_rate_per_h')}{u}/h; the space was not 80% of the way to its occupied level by noon on "
            f"{rec.get('not_recovered_pct')}% of scheduled days. Worsening health trends are listed with the signals above.")
    st = t.get("same_time") or {}
    if st.get("engine_extreme_pct") is not None:
        B.p(f"Compared with the same weekday and time over the previous 4 weeks, {st['flag_pct']}% of readings stand out, "
            f"against {st['engine_extreme_pct']}% flagged Extreme by the analysis with the selected baseline method.",
            size=9.5)


def _outside_section(B, f, c, u):
    """5b. Outside temperature: the figures and the AI (or built-in) reading of them."""
    o = f.get("outside_temperature") or {}
    if not o:
        return
    B.h1("5b. Outside temperature")
    rows = [["Readings with outside temperature", f"{o['readings_with_value']:,} of {o['readings_total']:,} ({o['coverage_pct']}%)"],
            ["Covered", f"{o['first_reading']} to {o['last_reading']}"],
            ["Outside temperature", f"{o['min']}-{o['max']}{u}, average {o['mean']}{u}"]]
    if o.get("gap_mean") is not None:
        rows += [["Gap (outside - value)", f"average {o['gap_mean']}{u}; largest {o['gap_max']}{u} ({o['gap_max_time']}); "
                                           f"smallest {o['gap_min']}{u} ({o['gap_min_time']})"],
                 ["Outside warmer than the value", f"{o['outside_warmer_pct']}% of the time"]]
    if o.get("gap_day") is not None:
        rows.append(["Gap by day / night", f"{o['gap_day']}{u} / {o['gap_night']}{u}"])
    if o.get("correlation_with_value") is not None:
        rows.append(["Value follows outside", f"{o['relationship']} (correlation {o['correlation_with_value']})"
                     + (f", {o['value_change_per_degree_outside']}{u} per degree" if o.get("value_change_per_degree_outside") is not None else "")])
    if o.get("extreme_pct_all") is not None:
        rows.append(["Extreme readings", f"{o['extreme_pct_when_outside_hottest_quarter']}% when hottest outside, "
                                         f"{o['extreme_pct_when_outside_coolest_quarter']}% when coolest, {o['extreme_pct_all']}% overall"])
    for p in o.get("per_site", []):
        rows.append([f"Coverage: {p['site']}", f"{p['readings_with_outside']:,} of {p['readings']:,} readings ({p['coverage_pct']}%)"])
    B.kv(rows)
    for b in (c.get("outside_temperature") or []):
        B.bullet(b)


# ------------------------------------------------------------------ report
def build_report(df_prepared: pd.DataFrame, f: dict, text, reference_name: str | None) -> bytes:
    c, u = text.content, f.get("units", "")
    B = Builder()
    loc = f["location"]
    period = f"{f['period_start'][:10]} to {f['period_end'][:10]}"

    B.p("Titanium Analytics", size=11, color=MUTED)
    title = B.doc.add_paragraph()
    _run(title, "Results Analysis and Recommendations", bold=True, size=20, color=GRAPHITE)
    sub = B.p(f"{loc}{f' ({u})' if u else ''}  |  {period}", size=11, color=MUTED)
    _bottom_rule(sub)
    B.footer(f"Titanium Analytics  |  {loc}, {period}")

    # Summary
    B.h1("Summary")
    B.p("This report reviews an exported results file from the Extreme & Change Analytics Lab using three methods: "
        "Extremes, Changes and Volatility. Each real abnormality is reported as location, condition, normal range, "
        "observed value, magnitude, duration and status.")
    for s in c["summary_bullets"]:
        B.bullet(s)
    s_in = f["settings_in_file"]
    B.kv([["Source file", f.get("source_name") or "Results of the current analysis"],
          ["Period", f"{f['period_start']} to {f['period_end']}"],
          ["Readings", f"{f['readings']:,}, about one every {f['interval_minutes']} minutes"
           + (f" ({', '.join(f'{v:,} {k}' for k, v in f['day_night_counts'].items())})" if f["day_night_counts"] else "")],
          ["Analysis settings in the file",
           f"Window {s_in['window']} (about {s_in['window_hours']} h), K_E {s_in['k_e']}" if s_in["window"] else "Not detected"],
          ["Reference", reference_name or "No reference document configured"]])

    # 1 normal behaviour
    B.h1("1. How this sensor normally behaves")
    B.p(c["normal_behavior"])
    B.table(["Hours", f"Typical value ({u})" if u else "Typical value"],
            [[b["hours"], f"{b['typical_min']}-{b['typical_max']}" if b["typical_min"] != b["typical_max"] else str(b["typical_min"])]
             for b in f["daily_cycle"]["blocks"]], [2.2, 4.3])
    B.image(_chart_daily(f, u), 5.8)
    B.image(_chart_overview(df_prepared, f, u), 6.2,
            "Shaded: abnormalities (orange) and data gaps (grey). Dashed line: typical value for each hour of the day.")

    # 2 extremes
    B.h1("2. Extremes: abnormalities found")
    B.p(f"Each reading was compared with the typical value for the same hour of the day. "
        f"Deviations larger than {f['deviation_threshold']}{u} lasting at least an hour are reported.")
    n = 0
    for g in f["data_gaps"]:
        n += 1
        B.h2(f"Abnormality {n}: Data gap")
        B.kv([["Location", loc], ["Condition", "No readings received"],
              ["Normal", f"A reading about every {f['interval_minutes']} minutes"],
              ["Observed", f"Last reading {g['start']}, next reading {g['end']}"],
              ["Magnitude", f"About {g['missing_readings']} readings missing"],
              ["Duration", g["duration"]], ["Status", "Resolved, readings resumed"]])
    if c.get("gap_note") and f["data_gaps"]:
        B.p(c["gap_note"])
    notes = c.get("abnormality_notes") or []
    for i, a in enumerate(f["abnormalities"]):
        n += 1
        note = notes[i] if i < len(notes) and isinstance(notes[i], dict) else {}
        title = note.get("title") or f"Unusually {'low' if a['direction'] == 'below' else 'high'} value"
        B.h2(f"Abnormality {n}: {title}")
        B.kv([["Location", loc],
              ["Condition", f"Unusually {'low' if a['direction'] == 'below' else 'high'} for the time of day"],
              ["Normal range", f"{a['typical_range']}{u}"],
              ["Observed", f"{a['observed_range']}{u}; {a['observed']}{u} at {a['peak_time']}"],
              ["Magnitude", f"Up to {abs(a['peak_deviation'])}{u} {a['direction']} typical"],
              ["Duration", f"{a['duration']} ({a['start']} to {a['end']}, {a['weekday']})"],
              ["Status", a["status"]]])
        for b in note.get("context", []) or []:
            B.bullet(b)
        if note.get("hypothesis"):
            B.p(note["hypothesis"], bold_lead="Hypothesis to investigate (not a conclusion): ")
    if n == 0:
        B.p("No substantial abnormality was found against the typical daily cycle.")
    if c.get("minor_observations"):
        B.h2("Minor observations")
        for m in c["minor_observations"]:
            B.bullet(m)

    # 3 / 4
    B.h1("3. Changes")
    for b in c["changes"]:
        B.bullet(b)
    B.h1("4. Volatility")
    for b in c["volatility"]:
        B.bullet(b)

    _trends_section(B, f, c, u)
    _outside_section(B, f, c, u)

    # 5
    B.h1("6. Why the engine flagged what it did")
    comp = f.get("window_comparison") or []
    if comp:
        head = [""] + [f"Window {r['window']} (about {r['hours']} h)" + (" - in file" if r["window"] == s_in["window"] else "")
                       for r in comp]
        rows = [["Extreme readings"] + [f"{r['extreme_readings']:,}" for r in comp],
                ["Non-normal readings"] + [f"{r['non_normal_readings']:,}" for r in comp],
                ["Separate events"] + [f"{r['events']:,}" for r in comp]]
        w = 6.5 / (len(comp) + 1)
        B.table(head, rows, [w] * (len(comp) + 1))
    B.p(c["flags_explanation"])

    # 6
    B.h1("7. Recommendations")
    B.h2("Building operations")
    for r in c["recommendations_operations"]:
        B.numbered(r.get("title", ""), r.get("text", ""))
    B.h2("Analytics engine and app")
    list_id = B.new_numbered_list()
    for r in c["recommendations_analytics"]:
        B.numbered(r.get("title", ""), r.get("text", ""), num_id=list_id)

    # 7
    if c.get("market_review"):
        B.h1("8. Market review: results against the reference document")
        B.table(["Promise in the document", "Today", "After the recommended fixes"],
                [[m.get("promise", ""), m.get("today", ""), m.get("after", "")] for m in c["market_review"]],
                [2.1, 2.2, 2.2])
        if c.get("market_note"):
            B.p(c["market_note"])

    B.h1("Limitations")
    for b in c["limitations"]:
        B.bullet(b)

    B.h1("About this report")
    about = [f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} by the Extreme & Change Analytics Lab.",
             "All tables and numbers were computed by the app from the results data."]
    if text.source == "openai":
        about.append(f"Wording written by OpenAI ({text.model}) from those facts and the reference document.")
        if text.removed_sentences:
            about.append(f"{len(text.removed_sentences)} AI sentence(s) were removed because they contained numbers "
                         f"not found in the data.")
    else:
        about.append(text.note or "Plain wording built by the app (AI not used).")
    for a in about:
        B.p(a, size=9, color=MUTED)
    return B.bytes()
