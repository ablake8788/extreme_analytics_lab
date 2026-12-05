"""
charts3d.py - 3D versions of every report chart (matplotlib, PNG bytes).

The report modules (report_generator, report_docx, report_xlsx_charts) call
these when 3D charts are switched on, and fall back to their flat 2D chart if
anything here fails, so a report is never lost because of a chart.

Switch (config.ini, overridden by config.local.ini on one PC, or the
APP_CHART_STYLE environment variable):

    [reports]
    chart_style = 3d      ; 3d (default) or 2d

The look follows the 3D charts in the comparison reports: light panes, soft
grid, shaded bars, the value drawn as a ribbon with a pale curtain below it.
"""
from __future__ import annotations

import io
import logging
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker as mticker  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import ListedColormap, Normalize  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
from mpl_toolkits.mplot3d import Axes3D  # noqa: E402,F401  (registers the 3d projection)
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

log = logging.getLogger(__name__)

# palette shared with the 2D charts
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
LINE = "#2f6fed"
INK, INK2, GRID, BAND, SURF = "#0b0b0b", "#52514e", "#e6e6e6", "#e3e8ef", "#ffffff"
GAP, ABN = "#fbe3d6", "#fdf1de"
SEQ = ["#f4f8fd", "#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
PANE = (0.965, 0.97, 0.98, 1.0)

ELEV, AZIM = 20, -62          # default viewing angle


# --------------------------------------------------------------------- switch
def _style_from_ini() -> str:
    """[reports] chart_style from config.ini, overridden by config.local.ini
    (same files and order as every other setting, see server_settings)."""
    try:
        from app.server_settings import _read_ini
        return _read_ini().get("reports", "chart_style", fallback="")
    except Exception:  # noqa: BLE001 - a broken ini must not break reports
        return ""


def chart_style() -> str:
    """'3d' or '2d'. APP_CHART_STYLE, then config.local.ini, then config.ini;
    default 3d."""
    s = (os.environ.get("APP_CHART_STYLE") or _style_from_ini() or "3d").strip().lower()
    return "2d" if s in ("2d", "flat", "2", "off", "false", "no") else "3d"


def enabled() -> bool:
    return chart_style() == "3d"


def run(name: str, fn, *args, **kwargs):
    """Call a 3D chart; on any error log it and return None so the caller can
    draw its 2D chart instead."""
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001
        log.exception("3D chart %s failed; using the 2D chart", name)
        plt.close("all")
        return None


# -------------------------------------------------------------------- helpers
def _ax3d(fig, rect=(0.0, 0.0, 1.0, 0.9), aspect=(3.2, 1.0, 1.15), elev=ELEV, azim=AZIM, zoom=1.2):
    """A 3D axes placed at rect = (left, bottom, width, height) in figure
    fractions. Drawing order = the order artists are added (computed_zorder
    off), so every chart adds back-to-front."""
    ax = fig.add_axes(rect, projection="3d", computed_zorder=False)
    ax.view_init(elev=elev, azim=azim)
    ax.set_box_aspect(aspect, zoom=zoom)
    for a in (ax.xaxis, ax.yaxis, ax.zaxis):
        a.set_pane_color(PANE)
        a._axinfo["grid"]["color"] = (0.86, 0.86, 0.86, 1)
        a._axinfo["grid"]["linewidth"] = 0.6
    ax.tick_params(axis="both", labelsize=7.5, colors=INK2, pad=1)
    ax.tick_params(axis="z", pad=3)
    return ax


def _head(fig, x, y, text, size=10.5):
    """Chart or panel title placed in figure coordinates (3D axes titles
    float in odd places)."""
    fig.text(x, y, text, fontsize=size, fontweight="bold", color=INK, ha="left", va="top")


def _png(fig, note=None, dpi=150) -> bytes:
    # a zoomed 3D box reaches past its axes rectangle; never clip the data
    for a in fig.axes:
        if getattr(a, "name", "") == "3d":
            for art in a.get_children():
                try:
                    art.set_clip_on(False)
                except Exception:  # noqa: BLE001
                    pass
    if note:
        fig.text(0.01, 0.005, note, fontsize=7.5, color=INK2, ha="left", va="bottom")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.12, facecolor=SURF, dpi=dpi)
    plt.close(fig)
    return _trim(buf.getvalue())


def _trim(png: bytes, margin=14) -> bytes:
    """Cut the empty border a 3D axes leaves around its box."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("RGB")
        a = np.asarray(im)
        ink = (255 - a.min(axis=2)) > 8            # any channel more than 8 below white
        rows, cols = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
        if not len(rows):
            return png
        l, t, r, b = cols[0], rows[0], cols[-1] + 1, rows[-1] + 1
        im = im.crop((max(l - margin, 0), max(t - margin, 0), min(r + margin, im.width), min(b + margin, im.height)))
        out = io.BytesIO(); im.save(out, format="PNG", compress_level=6)
        return out.getvalue()
    except Exception:  # noqa: BLE001 - trimming is cosmetic
        return png


def _num(x) -> np.ndarray:
    """Timestamps -> matplotlib date numbers; anything else -> float."""
    s = pd.Series(x)
    if pd.api.types.is_datetime64_any_dtype(s):
        return mdates.date2num(pd.to_datetime(s).dt.tz_localize(None) if s.dt.tz is not None else s)
    return s.astype(float).to_numpy()


def _date_axis(ax, xnum, fmt=None):
    span = float(np.nanmax(xnum) - np.nanmin(xnum)) if len(xnum) else 0
    if fmt is None:
        fmt = "%b %Y" if span > 120 else "%b %d"
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=7))
    ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt))


def _segments(xnum, y, max_gap):
    """Split a series where the x step is larger than max_gap (data gaps) so
    ribbons do not bridge missing data."""
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(y) & np.isfinite(xnum)
    xnum, y = xnum[ok], y[ok]
    if len(xnum) < 2:
        return [(xnum, y)]
    cut = np.where(np.diff(xnum) > max_gap)[0] + 1
    return list(zip(np.split(xnum, cut), np.split(y, cut)))


def _ribbon(ax, xnum, y, depth, color, floor, y0=0.0, curtain=True, lw=1.1, max_gap=None, label=None):
    """The value line as a 3D ribbon (extruded in depth) with a pale curtain
    down to the floor."""
    dense = len(xnum) > 400            # a ribbon on thousands of zig-zags reads as a solid block
    if max_gap is None and len(xnum) > 2:
        step = np.nanmedian(np.diff(xnum))
        max_gap = step * 4 if step > 0 else np.inf
    first = True
    for xs, ys in _segments(np.asarray(xnum, float), y, max_gap if max_gap is not None else np.inf):
        if len(xs) < 2:
            continue
        if curtain:
            Zc = np.vstack([np.full_like(ys, floor), ys])
            ax.plot_surface(np.vstack([xs, xs]), np.full((2, len(xs)), y0), Zc, color=color, alpha=0.08 if dense else 0.12,
                            linewidth=0, shade=False, rstride=1, cstride=1)
        if not dense:
            X = np.vstack([xs, xs]); Y = np.vstack([np.full_like(xs, y0), np.full_like(xs, y0 + depth)])
            ax.plot_surface(X, Y, np.vstack([ys, ys]), color=color, alpha=0.9, linewidth=0, shade=False, rstride=1, cstride=1)
        ax.plot(xs, np.full_like(xs, y0), ys, color=color, lw=lw * (0.8 if dense else 1.3), label=label if first else None)
        first = False


def _band(ax, xnum, lo, hi, yb, color=BAND, alpha=0.55):
    """Normal range as a translucent wall behind the value."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    ok = np.isfinite(lo) & np.isfinite(hi)
    if ok.sum() < 2:
        return
    xs = np.asarray(xnum, float)[ok]
    ax.plot_surface(np.vstack([xs, xs]), np.full((2, len(xs)), yb), np.vstack([lo[ok], hi[ok]]),
                    color=color, alpha=alpha, linewidth=0, shade=False, rstride=1, cstride=1)
    if len(xs) <= 400:                  # edge lines only when they stay readable
        ax.plot(xs, np.full_like(xs, yb), hi[ok], color="#c0392b", lw=0.7, ls="--", alpha=0.5)
        ax.plot(xs, np.full_like(xs, yb), lo[ok], color="#c0392b", lw=0.7, ls="--", alpha=0.5)


def _floor_span(ax, x0, x1, ylo, yhi, z, color, alpha=0.9):
    verts = [[(x0, ylo, z), (x1, ylo, z), (x1, yhi, z), (x0, yhi, z)]]
    ax.add_collection3d(Poly3DCollection(verts, facecolor=color, edgecolor="none", alpha=alpha))


def _wall_span(ax, x0, x1, y, z0, z1, color, alpha=0.55):
    verts = [[(x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)]]
    ax.add_collection3d(Poly3DCollection(verts, facecolor=color, edgecolor="none", alpha=alpha))


def _zlim(ax, lo, hi, pad=0.06):
    lo, hi = float(np.nanmin(lo)), float(np.nanmax(hi))
    if not np.isfinite(lo) or not np.isfinite(hi):
        lo, hi = 0.0, 1.0
    if hi == lo:
        hi = lo + 1
    span = hi - lo
    ax.set_zlim(lo - span * pad, hi + span * pad)
    return lo - span * pad


def _bars(ax, xs, heights, color, width=0.62, depth=0.6, y0=0.0, bottom=None, labels=None, fmt=None, edge=SURF):
    xs = np.asarray(xs, float); h = np.nan_to_num(np.asarray(heights, float))
    b = np.zeros_like(h) if bottom is None else np.nan_to_num(np.asarray(bottom, float))
    colors = color if isinstance(color, (list, tuple, np.ndarray)) and len(color) == len(xs) and not isinstance(color, str) else [color] * len(xs)
    # back-to-front so nearer bars are drawn over farther ones
    for i in np.argsort(-xs):
        if h[i] <= 0:
            continue
        ax.bar3d(xs[i] - width / 2, y0, b[i], width, depth, h[i], color=colors[i], shade=True,
                 edgecolor=edge, linewidth=0.25)
    if labels and fmt:
        for x, hh, bb in zip(xs, h, b):
            if hh > 0:
                ax.text(x, y0 + depth / 2, bb + hh * 1.04, fmt(hh), fontsize=7, ha="center", va="bottom", color=INK, fontweight="bold")


def _flat_y(ax):
    ax.set_yticks([])
    ax.yaxis.line.set_color((1, 1, 1, 0))


def _legend(fig_or_ax, handles, loc="upper left", ncol=4, anchor=None, fs=7.5):
    kw = dict(loc=loc, ncol=ncol, fontsize=fs, frameon=False, handlelength=1.4, columnspacing=1.2)
    if anchor is not None:
        kw["bbox_to_anchor"] = anchor
    fig_or_ax.legend(handles=handles, **kw)


def _pct_fmt(ax_axis, decimals=0):
    ax_axis.set_major_formatter(mticker.PercentFormatter(1, decimals=decimals))


# ===================================================================== charts
# report_generator.render_chart_png (statistical report / chart download)
STATE_COLORS = {
    "Extreme triggered": "#b5316b",
    "Extreme/elevated": "#b5316b",
    "Persistent": "#c9860a",
    "Confirmed/Materialized Shift": "#c0392b",
    "Persistence ends": "#7b8794",
}


def analysis_chart(table: pd.DataFrame, value_label: str, ext_params) -> bytes:
    t = table.copy()
    t["Timestamp"] = pd.to_datetime(t["Timestamp"], errors="coerce")
    is_dt = t["Timestamp"].notna().any()
    x = _num(t["Timestamp"]) if is_dt else np.arange(len(t), dtype=float)
    v = pd.to_numeric(t["Value"], errors="coerce").to_numpy(float)
    n = len(t)

    fig = plt.figure(figsize=(12, 6.4), dpi=150)
    fig.patch.set_facecolor(SURF)
    ax = _ax3d(fig, (0.0, 0.0, 1.0, 0.84), aspect=(3.4, 0.9, 1.15), zoom=1.5)
    has_band = "UpperLimit" in t.columns and t["UpperLimit"].notna().any()
    lo_all = [np.nanmin(v)]; hi_all = [np.nanmax(v)]
    if has_band:
        lo_all.append(np.nanmin(t["LowerLimit"])); hi_all.append(np.nanmax(t["UpperLimit"]))
    from app.services.report_generator import reference_series
    ref = reference_series(table, value_label)
    if ref and not ref[2]:
        ref = None                       # other units than the value: shown on the flat chart only
    if ref:
        lo_all.append(np.nanmin(ref[1])); hi_all.append(np.nanmax(ref[1]))
    floor = _zlim(ax, min(lo_all), max(hi_all))
    span = x.max() - x.min() if n > 1 else 1
    from app.services.report_generator import series_blocks
    blocks = series_blocks(table) or [(0, n, value_label, LINE)]
    lanes = [0.0] if len(blocks) == 1 else list(np.linspace(0.0, 0.62, len(blocks)))   # one lane per sensor
    if has_band:
        for a, b, _, _ in blocks:
            _band(ax, x[a:b], t["LowerLimit"].iloc[a:b], t["UpperLimit"].iloc[a:b], yb=1.0)
    handles = []
    for (a, b, label, color), y0 in zip(blocks, lanes):
        _ribbon(ax, x[a:b], v[a:b], depth=0.2 if len(blocks) == 1 else 0.12, color=color, floor=floor, y0=y0)
        handles.append(Line2D([], [], color=color, lw=2.5, label=label))
    if has_band:
        handles.append(Patch(color=BAND, label="Normal range (upper/lower limit)"))
    if ref:                              # outside temperature: a bright red line along the back wall,
        from app.services.data_loader import REFERENCE_COLOR     # one per site / sensor (solid, dashed ...)
        from app.services.report_generator import REF_STYLES, short_series_names
        names = short_series_names([x[2] for x in blocks])
        for k, (a, b, label, _) in enumerate(blocks):
            ys = ref[1][a:b]
            if np.isfinite(ys).sum() < 2:
                continue
            ls = REF_STYLES[k % len(REF_STYLES)]
            ax.plot(x[a:b], np.full(b - a, 1.02), ys, color=REFERENCE_COLOR, lw=1.6, ls=ls, zorder=6)
            name = f"Outside temp - {names[k]}" if len(blocks) > 1 else ref[0]
            handles.append(Line2D([], [], color=REFERENCE_COLOR, lw=2.5, ls=ls, label=name))
    size = 26 if n <= 300 else 14 if n <= 2000 else 8
    lane_of = np.zeros(n)
    for (a, b, _, _), y0 in zip(blocks, lanes):
        lane_of[a:b] = y0
    for state, color in STATE_COLORS.items():
        sub = t[t["State"] == state] if "State" in t.columns else t.iloc[0:0]
        if sub.empty:
            continue
        pos = t.index.get_indexer(sub.index)
        sx = _num(sub["Timestamp"]) if is_dt else sub.index.to_numpy(float)
        ax.scatter(sx, lane_of[pos], pd.to_numeric(sub["Value"], errors="coerce"), color=color, s=size,
                   edgecolor="white", linewidth=0.3, depthshade=False)
        if state not in [h.get_label() for h in handles]:
            handles.append(Line2D([], [], marker="o", ls="", color=color, label=state))
    ax.set_xlim(x.min() - span * 0.01, x.max() + span * 0.01)
    ax.set_ylim(-0.1, 1.1)
    _flat_y(ax)
    if is_dt:
        _date_axis(ax, x)
    ax.set_zlabel(value_label, fontsize=9, color=INK2, labelpad=6)
    _head(fig, 0.02, 0.985, f"Extreme / Persistence Detection ({ext_params.baseline_method}, "
                            f"W={ext_params.window}, Kₑ={ext_params.k_e}, Kₚ={ext_params.k_p}, Nₘ={ext_params.n_m})", 12)
    _legend(fig, handles, loc="upper left", ncol=min(len(handles), 4), anchor=(0.015, 0.935))
    if ref:                              # the gap between outside and the value, written under the chart
        from app.services.report_generator import gap_note, outside_gap_stats
        note = gap_note(outside_gap_stats(table, value_label))
        if note:
            return _png(fig, note)
    return _png(fig)


# report_docx._chart_daily (AI Word report: typical daily cycle)
def daily_cycle(f, units) -> bytes:
    hourly = pd.DataFrame(f["daily_cycle"]["hourly"])
    hrs = hourly["hour"].to_numpy(float); typ = hourly["typical"].to_numpy(float)
    fig = plt.figure(figsize=(10, 3.9), dpi=170)
    ax = _ax3d(fig, (0.0, 0.0, 1.0, 0.9), aspect=(3.6, 0.7, 1.0), elev=18, azim=-70, zoom=1.55)
    out = f.get("outside_temperature") or {}
    from app.services.report_generator import same_units
    oh = pd.DataFrame(out["hourly"]) if out.get("hourly") and same_units(out.get("column", ""), units) else None
    lo, hi = np.nanmin(typ), np.nanmax(typ)
    if oh is not None:                   # the bars' scale also holds the outside temperature
        lo, hi = min(lo, oh["typical"].min()), max(hi, oh["typical"].max())
    base = lo - (hi - lo) * 0.35 if hi > lo else lo - 1
    norm = Normalize(lo, hi if hi > lo else lo + 1)
    cmap = ListedColormap(SEQ[2:])
    _bars(ax, hrs, typ - base, [cmap(norm(t)) for t in typ], width=0.7, depth=0.6, bottom=np.full_like(typ, base))
    ax.plot(hrs, np.full_like(hrs, 0.3), typ + (hi - base) * 0.01, color=INK, lw=1.0, marker="o", ms=2.5)
    ax.set_zlim(base, hi + (hi - base) * 0.08)
    if oh is not None:                   # outside temperature by hour: bright red line behind the bars
        from app.services.data_loader import REFERENCE_COLOR
        ax.plot(oh["hour"].to_numpy(float), np.full(len(oh), 0.95), oh["typical"].to_numpy(float),
                color=REFERENCE_COLOR, lw=1.6, marker="o", ms=2.5)
        _legend(fig, [Line2D([], [], color=INK, lw=1, marker="o", ms=3, label="Typical (median)"),
                      Line2D([], [], color=REFERENCE_COLOR, lw=2, marker="o", ms=3, label=f"{out['column']} (median)")],
                loc="upper right", ncol=2, anchor=(0.985, 0.985))
    ax.set_xticks(range(0, 24, 2)); ax.set_xlabel("Hour of day", fontsize=8, color=INK2, labelpad=6)
    _flat_y(ax)
    ax.set_zlabel(units or "Value", fontsize=8, color=INK2, labelpad=4)
    _head(fig, 0.02, 0.98, "Typical daily cycle (median for each hour)", 10)
    return _png(fig)


# report_docx._chart_overview (AI Word report: whole period)
def period_overview(d: pd.DataFrame, f, units) -> bytes:
    prof = {h["hour"]: h["typical"] for h in f["daily_cycle"]["hourly"]}
    x = _num(d["Timestamp"]); v = pd.to_numeric(d["Value"], errors="coerce").to_numpy(float)
    typ = d["Timestamp"].dt.hour.map(prof).to_numpy(float)
    fig = plt.figure(figsize=(10, 4.8), dpi=170)
    ax = _ax3d(fig, (0.0, 0.06, 1.0, 0.84), aspect=(3.6, 0.9, 1.1), zoom=1.5)
    from app.services.report_generator import reference_traces, same_units
    ref, traces = reference_traces(d, x)
    if traces and not same_units(ref, units):
        traces = []                      # other units than the value: on the flat chart only
    zlo, zhi = min(np.nanmin(v), np.nanmin(typ)), max(np.nanmax(v), np.nanmax(typ))
    for _, _, ys, _ in traces:
        zlo, zhi = min(zlo, np.nanmin(ys)), max(zhi, np.nanmax(ys))
    floor = _zlim(ax, zlo, zhi)
    top = ax.get_zlim()[1]
    for a in f["abnormalities"]:
        x0, x1 = mdates.date2num(pd.Timestamp(a["start"])), mdates.date2num(pd.Timestamp(a["end"]))
        _wall_span(ax, x0, x1, 1.1, floor, top, ABN, 0.8)
        _floor_span(ax, x0, x1, -0.1, 1.1, floor, "#f6c88f", 0.85)
    for g in f["data_gaps"]:
        x0, x1 = mdates.date2num(pd.Timestamp(g["start"])), mdates.date2num(pd.Timestamp(g["end"]))
        _wall_span(ax, x0, x1, 1.1, floor, top, "#e6eaee", 0.9)
        _floor_span(ax, x0, x1, -0.1, 1.1, floor, "#c9d0d8", 0.85)
    gap_days = max(60, 4 * float(f.get("interval_minutes") or 15)) / 1440
    ax.plot(x, np.full_like(x, 0.8), typ, color="#8a96a3", lw=0.8, ls="--")
    from app.services.report_generator import frame_series
    series = frame_series(d) or [("Measured", LINE, np.ones(len(d), dtype=bool))]
    lanes = [0.0] if len(series) == 1 else list(np.linspace(0.0, 0.55, len(series)))   # one lane per sensor
    for (label, color, m), y0 in zip(series, lanes):
        o = np.argsort(x[m], kind="stable")
        _ribbon(ax, x[m][o], v[m][o], depth=0.15 if len(series) == 1 else 0.1, color=color, floor=floor, y0=y0,
                lw=0.9, max_gap=gap_days)
    from app.services.data_loader import REFERENCE_COLOR
    for name, xs, ys, ls in traces:      # outside temperature, bright red, along the back
        ax.plot(xs.astype(float), np.full(len(xs), 1.02), ys, color=REFERENCE_COLOR, lw=1.0, ls=ls)
    ax.set_xlim(x.min(), x.max()); ax.set_ylim(-0.1, 1.1); _flat_y(ax)
    _date_axis(ax, x, "%b %d")
    ax.set_zlabel(units or "Value", fontsize=8, color=INK2, labelpad=4)
    _head(fig, 0.02, 0.985, f"{f['location']}: {f['period_start'][:10]} to {f['period_end'][:10]}", 10)
    h = [Line2D([], [], color=c, lw=2.5, label=lab if len(series) > 1 or lab != "Measured" else "Measured")
         for lab, c, _ in series]
    h.append(Line2D([], [], color="#8a96a3", lw=1, ls="--", label="Typical for hour of day"))
    h += [Line2D([], [], color=REFERENCE_COLOR, lw=2, ls=ls, label=name) for name, _, _, ls in traces]
    if f["abnormalities"]:
        h.append(Patch(color="#f6c88f", label="Abnormality"))
    if f["data_gaps"]:
        h.append(Patch(color="#c9d0d8", label="Data gap"))
    _legend(fig, h, loc="upper left", ncol=2 if len(series) > 1 else 4, anchor=(0.015, 0.93))
    return _png(fig)


# ---------------------------------------------------- Excel report (dashboard)
def _month_ticks(ax, x, labs, n):
    ax.set_xticks(x)
    ax.set_xticklabels(labs, rotation=0 if n <= 6 else 40, ha="center" if n <= 6 else "right", fontsize=7.5)


def _month_aspect(n):
    return (max(2.0, min(n * 0.7, 4.2)), 0.8, 1.15)


def monthly_panels(mt, unit=""):
    labs = list(mt["label"]); x = np.arange(len(labs), dtype=float); n = len(labs)
    fig = plt.figure(figsize=(13, 7.6))
    spec = [("Extreme share", "Extreme readings, share of readings", lambda v: f"{v:.0%}", True),
            ("Confirmed share", "Confirmed/Materialized Shift, share of readings", lambda v: f"{v:.0%}", True),
            ("Sustained deviation (h)", "Sustained deviation (Persistent + Confirmed), hours", lambda v: f"{v:.0f}", False),
            ("Material changes per day", "Material changes per day", lambda v: f"{v:.1f}", False)]
    cells = [(0.0, 0.5), (0.5, 0.5), (0.0, 0.03), (0.5, 0.03)]
    for (col, title, fmt, pct), (cx, cy) in zip(spec, cells):
        ax = _ax3d(fig, (cx, cy, 0.5, 0.40), aspect=_month_aspect(n), elev=22, azim=-60, zoom=1.25)
        v = np.nan_to_num(mt[col].to_numpy(float))
        colors = [BLUE] * n
        if n and v.max() > 0:
            colors[int(np.nanargmax(v))] = ORANGE
        _bars(ax, x, v, colors, width=0.6, depth=0.6, labels=n <= 8, fmt=fmt)
        ax.set_zlim(0, (v.max() if n and v.max() > 0 else 1) * 1.22)
        if pct:
            _pct_fmt(ax.zaxis)
        _month_ticks(ax, x, labs, n); _flat_y(ax); ax.set_ylim(-0.3, 1.0); ax.set_xlim(-0.6, n - 0.4)
        _head(fig, cx + 0.02, cy + 0.455, title, 10)
    return _png(fig, "Orange bar = highest month for that measure.", dpi=130)


def events_and_directions(mt):
    labs = list(mt["label"]); x = np.arange(len(labs), dtype=float); n = len(labs)
    fig = plt.figure(figsize=(13, 4.9))
    a1 = _ax3d(fig, (0.0, 0.04, 0.48, 0.78), aspect=_month_aspect(n), elev=22, azim=-60, zoom=1.2)
    bottom = np.zeros(n)
    for col, c in [("Investigate", ORANGE), ("Review", BLUE), ("Monitor", AQUA)]:
        vals = np.nan_to_num(mt[col].to_numpy(float))
        _bars(a1, x, vals, c, width=0.6, depth=0.6, bottom=bottom)
        bottom = bottom + vals
    a1.set_zlim(0, max(bottom.max() if n else 1, 1) * 1.12)
    _month_ticks(a1, x, labs, n); _flat_y(a1); a1.set_ylim(-0.3, 1.0); a1.set_xlim(-0.6, n - 0.4)
    _head(fig, 0.02, 0.985, "Events by action", 10)
    _legend(fig, [Patch(color=c, label=l) for l, c in [("Investigate", ORANGE), ("Review", BLUE), ("Monitor", AQUA)]],
            loc="upper left", ncol=3, anchor=(0.015, 0.92))

    a2 = _ax3d(fig, (0.5, 0.04, 0.5, 0.78), aspect=(_month_aspect(n)[0], 1.7, 1.15), elev=24, azim=-58, zoom=1.15)
    rows = [("Upper – Day", ORANGE), ("Upper – Night", "#f3a47f"), ("Lower – Day", BLUE), ("Lower – Night", "#8fb7ea")]
    top = 1
    for j, (col, c) in reversed(list(enumerate(rows))):        # back row first
        vals = np.nan_to_num(mt[col].to_numpy(float)); top = max(top, vals.max() if n else 1)
        _bars(a2, x, vals, c, width=0.55, depth=0.55, y0=j * 0.8)
    a2.set_zlim(0, top * 1.1); a2.set_xlim(-0.6, n - 0.4)
    _month_ticks(a2, x, labs, n)
    a2.set_yticks([j * 0.8 + 0.27 for j in range(4)]); a2.set_yticklabels([r[0] for r in rows], fontsize=7, ha="left")
    _head(fig, 0.52, 0.985, "Extreme readings by direction and time of day", 10)
    _legend(fig, [Patch(color=c, label=l) for l, c in rows], loc="upper left", ncol=4, anchor=(0.515, 0.92))
    return _png(fig, "Lighter colour = night. Investigate = Confirmed shift, Review = Persistent, Monitor = shorter events.", dpi=130)


def daily_overview(df, gaps, unit=""):
    d = df.set_index("Timestamp").Value.resample("D").agg(["mean", "min", "max"])
    e = df.set_index("Timestamp").resample("D").agg({"ExtremeFlag": "mean", "ConfirmedShiftFlag": "sum",
                                                    "State": lambda s: (s == "Persistent").sum()})
    ivl = df.Timestamp.diff().dt.total_seconds().median() / 3600
    x = mdates.date2num(d.index.to_pydatetime()); ndays = len(x)
    fig = plt.figure(figsize=(13, 11))
    asp = (3.8, 0.7, 1.0)
    w = 0.75 if ndays < 60 else 0.9
    flat_edge = ndays > 60

    def panel(k):
        return _ax3d(fig, (0.0, 0.67 - k * 0.33, 1.0, 0.27), aspect=asp, zoom=1.75)

    a1 = panel(0)
    from app.services.data_loader import REFERENCE_COLOR
    from app.services.report_generator import frame_reference, frame_series as _fs, REF_STYLES, same_units
    ref = frame_reference(df)
    outs = []                            # outside temperature: daily mean of each site, bright red
    if ref and same_units(ref, unit):
        ser = _fs(df) or [("", None, np.ones(len(df), dtype=bool))]
        for k, (lab, _, m) in enumerate(ser):
            od = pd.to_numeric(df[m].set_index("Timestamp")[ref], errors="coerce").resample("D").mean().dropna()
            if len(od):
                outs.append((f"{ref} (daily mean)" + (f" - {lab.split(' · ')[0]}" if len(ser) > 1 and lab else ""),
                             mdates.date2num(od.index.to_pydatetime()), od.to_numpy(float), REF_STYLES[k % len(REF_STYLES)]))
    zlo, zhi = d["min"].min(), d["max"].max()
    for _, _, ys, _ in outs:
        zlo, zhi = min(zlo, ys.min()), max(zhi, ys.max())
    floor = _zlim(a1, zlo, zhi)
    top = a1.get_zlim()[1]
    for g in gaps.itertuples(index=False):
        if g.hours >= 6:
            x0, x1 = mdates.date2num(pd.Timestamp(g.frm)), mdates.date2num(pd.Timestamp(g.to))
            _wall_span(a1, x0, x1, 1.1, floor, top, GAP, 0.8); _floor_span(a1, x0, x1, -0.1, 1.1, floor, GAP, 0.95)
    from app.services.report_generator import frame_series
    series = frame_series(df)
    if len(series) > 1:     # one daily mean per site / SensorID, each in its own colour and lane
        hs = []
        for (label, color, m), y0 in zip(series, np.linspace(0.0, 0.55, len(series))):
            ds = df[m].set_index("Timestamp").Value.resample("D").agg(["mean", "min", "max"]).dropna()
            xs = mdates.date2num(ds.index.to_pydatetime())
            _band(a1, xs, ds["min"], ds["max"], yb=1.0, color=BAND, alpha=0.5)
            _ribbon(a1, xs, ds["mean"].to_numpy(float), depth=0.12, color=color, floor=floor, y0=y0, max_gap=1.5)
            hs.append(Line2D([], [], color=color, lw=2.5, label=f"{label}: daily mean"))
        hs += [Patch(color=BAND, label="Daily min – max"), Patch(color=GAP, label="Data gap (6 h or more)")]
    else:
        _band(a1, x, d["min"], d["max"], yb=1.0, color=BAND, alpha=0.8)
        _ribbon(a1, x, d["mean"], depth=0.25, color=BLUE, floor=floor, max_gap=1.5)
        hs = [Line2D([], [], color=BLUE, lw=2, label="Daily mean" + (f" ({series[0][0]})" if series else "")),
              Patch(color=BAND, label="Daily min – max"), Patch(color=GAP, label="Data gap (6 h or more)")]
    for name, xs, ys, ls in outs:
        a1.plot(xs, np.full(len(xs), 1.02), ys, color=REFERENCE_COLOR, lw=1.6, ls=ls)
        hs.append(Line2D([], [], color=REFERENCE_COLOR, lw=2, ls=ls, label=name))
    a1.set_xlim(x.min() - 0.5, x.max() + 0.5); a1.set_ylim(-0.1, 1.1); _flat_y(a1); _date_axis(a1, x)
    _head(fig, 0.02, 0.995, f"Daily value ({unit})" if unit else "Daily value", 10)
    _legend(fig, hs, loc="upper left", ncol=2 if len(series) > 1 else 3, anchor=(0.015, 0.975))

    a2 = panel(1)
    pers = np.nan_to_num(e["State"].to_numpy(float) * ivl); conf = np.nan_to_num(e["ConfirmedShiftFlag"].to_numpy(float) * ivl)
    _bars(a2, x, pers, BLUE, width=w, depth=0.6, edge=BLUE if flat_edge else SURF)
    _bars(a2, x, conf, ORANGE, width=w, depth=0.6, bottom=pers, edge=ORANGE if flat_edge else SURF)
    a2.set_zlim(0, max((pers + conf).max(), 1) * 1.1)
    a2.set_xlim(x.min() - 0.5, x.max() + 0.5); a2.set_ylim(-0.1, 1.1); _flat_y(a2); _date_axis(a2, x)
    a2.set_zlabel("hours", fontsize=8, color=INK2, labelpad=2)
    _head(fig, 0.02, 0.665, "Hours in Persistent and Confirmed-shift states per day", 10)
    _legend(fig, [Patch(color=BLUE, label="Persistent"), Patch(color=ORANGE, label="Confirmed shift")],
            ncol=2, anchor=(0.015, 0.645))

    a3 = panel(2)
    ex = np.nan_to_num(e["ExtremeFlag"].to_numpy(float))
    _bars(a3, x, ex, BLUE, width=w, depth=0.6, edge=BLUE if flat_edge else SURF)
    a3.set_zlim(0, max(ex.max(), 0.05) * 1.1); _pct_fmt(a3.zaxis)
    a3.set_xlim(x.min() - 0.5, x.max() + 0.5); a3.set_ylim(-0.1, 1.1); _flat_y(a3); _date_axis(a3, x)
    _head(fig, 0.02, 0.335, "Share of readings flagged Extreme per day", 10)
    return _png(fig, dpi=130)


def hour_heatmap(df):
    """Share of readings flagged Extreme by hour of day and month as a 3D bar
    landscape, plus upper/lower extremes by hour."""
    t = df.assign(h=df.Timestamp.dt.hour, m=df.Timestamp.dt.to_period("M"))
    p = t.pivot_table(index="m", columns="h", values="ExtremeFlag", aggfunc="mean").reindex(columns=range(24))
    up = t[t.ExtremeDirection == "upper"].groupby("h").size().reindex(range(24), fill_value=0)
    lo = t[t.ExtremeDirection == "lower"].groupby("h").size().reindex(range(24), fill_value=0)
    nm = len(p)
    H = 7.6 + 0.25 * nm
    fig = plt.figure(figsize=(13, H))
    top_h = 0.55
    a1 = _ax3d(fig, (0.0, 1 - top_h - 0.05, 0.93, top_h), aspect=(3.4, max(0.7, 0.35 * nm), 1.0),
               elev=32, azim=-58, zoom=1.25)
    vmax = max(0.3, float(np.nanmax(p.values)) if p.size and np.isfinite(p.values).any() else 0.3)
    cmap = ListedColormap(SEQ); norm = Normalize(0, vmax)
    vals = np.nan_to_num(p.values)
    for i in reversed(range(nm)):                       # back months first
        for h in range(23, -1, -1):
            v = vals[i, h]
            a1.bar3d(h - 0.4, i - 0.4, 0, 0.8, 0.8, max(v, vmax * 0.004), color=cmap(norm(max(v, vmax * 0.06))),
                     shade=True, edgecolor=SURF, linewidth=0.2)
    a1.set_xticks(range(0, 24, 2)); a1.set_xticklabels([f"{h:02d}" for h in range(0, 24, 2)])
    a1.set_yticks(range(nm)); a1.set_yticklabels([m.strftime("%b %Y") for m in p.index], fontsize=7.5, ha="left")
    a1.set_zlim(0, vmax * 1.05); _pct_fmt(a1.zaxis)
    a1.set_xlabel("hour of day", fontsize=8, color=INK2, labelpad=4)
    _head(fig, 0.02, 0.995, "Share of readings flagged Extreme, by hour of day and month", 10)
    cax = fig.add_axes((0.94, 1 - top_h + 0.08, 0.012, top_h - 0.22))
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm); sm.set_array([])
    cb = fig.colorbar(sm, cax=cax); _pct_fmt(cb.ax.yaxis); cb.outline.set_visible(False); cb.ax.tick_params(labelsize=7)

    a2 = _ax3d(fig, (0.0, 0.0, 0.93, 0.36), aspect=(3.4, 0.8, 0.9), elev=22, azim=-62, zoom=1.7)
    hx = np.arange(24, dtype=float)
    _bars(a2, hx, lo.values, BLUE, width=0.7, depth=0.5, y0=0.75)
    _bars(a2, hx, up.values, ORANGE, width=0.7, depth=0.5, y0=0.0)
    a2.set_zlim(0, max(up.max(), lo.max(), 1) * 1.1)
    a2.set_xticks(range(0, 24, 2)); a2.set_xticklabels([f"{h:02d}" for h in range(0, 24, 2)])
    a2.set_yticks([0.25, 1.0]); a2.set_yticklabels(["Upper", "Lower"], fontsize=7.5, ha="left")
    a2.set_xlabel("hour of day", fontsize=8, color=INK2, labelpad=4)
    yb = 0.36 + 0.03
    _head(fig, 0.02, yb + 0.02, "Upper and lower extremes by hour of day (whole period)", 10)
    _legend(fig, [Patch(color=ORANGE, label="Upper extremes"), Patch(color=BLUE, label="Lower extremes")],
            loc="upper left", ncol=2, anchor=(0.015, yb))
    return _png(fig, dpi=130)


def month_detail(s, gaps, title="", unit=""):
    x = _num(s.Timestamp); v = s.Value.to_numpy(float)
    fig = plt.figure(figsize=(14, 5.6))
    ax = _ax3d(fig, (0.0, 0.07, 1.0, 0.8), aspect=(3.8, 0.8, 1.0), zoom=1.65)
    from app.services.report_generator import reference_traces, same_units
    ref, traces = reference_traces(s, x)
    if traces and not same_units(ref, unit):
        traces = []
    zlo, zhi = min(np.nanmin(v), np.nanmin(s.LowerLimit)), max(np.nanmax(v), np.nanmax(s.UpperLimit))
    for _, _, ys, _ in traces:
        zlo, zhi = min(zlo, np.nanmin(ys)), max(zhi, np.nanmax(ys))
    floor = _zlim(ax, zlo, zhi)
    top = ax.get_zlim()[1]
    for g in gaps.itertuples(index=False):
        if s.Timestamp.min() <= pd.Timestamp(g.to) and pd.Timestamp(g.frm) <= s.Timestamp.max():
            x0 = max(mdates.date2num(pd.Timestamp(g.frm)), x.min()); x1 = min(mdates.date2num(pd.Timestamp(g.to)), x.max())
            _wall_span(ax, x0, x1, 1.1, floor, top, GAP, 0.8); _floor_span(ax, x0, x1, -0.1, 1.1, floor, GAP, 0.95)
    _band(ax, x, s.LowerLimit, s.UpperLimit, yb=1.0, color=BAND, alpha=0.85)
    cs = s.ConfirmedShiftFlag.astype(bool).to_numpy()
    if cs.any():
        idx = np.where(cs)[0]; runs = np.split(idx, np.where(np.diff(idx) > 1)[0] + 1)
        step = np.nanmedian(np.diff(x)) if len(x) > 1 else 0
        for r in runs:
            _floor_span(ax, x[r[0]], x[r[-1]] + step, -0.1, 0.35, floor, ORANGE, 0.75)
    from app.services.report_generator import frame_series
    series = frame_series(s)
    lanes = [0.0] if len(series) < 2 else list(np.linspace(0.0, 0.5, len(series)))
    if len(series) > 1:     # one value ribbon per site / SensorID, each in its own colour and lane
        for (label, color, m), y0 in zip(series, lanes):
            o = np.argsort(x[m], kind="stable")
            _ribbon(ax, x[m][o], v[m][o], depth=0.08, color=color, floor=floor, y0=y0, lw=0.8)
    else:
        _ribbon(ax, x, v, depth=0.12, color=series[0][1] if series else "#5f6b77", floor=floor, lw=0.8)
    lane_of = np.zeros(len(s))
    for (_, _, m), y0 in zip(series, lanes):
        lane_of[m] = y0
    up = s[s.ExtremeDirection == "upper"]; lo = s[s.ExtremeDirection == "lower"]
    pos = {i: k for k, i in enumerate(s.index)}
    ax.scatter(_num(up.Timestamp), lane_of[[pos[i] for i in up.index]], up.Value, s=10, color=ORANGE, edgecolor="white", linewidth=0.2, depthshade=False)
    ax.scatter(_num(lo.Timestamp), lane_of[[pos[i] for i in lo.index]], lo.Value, s=10, color=BLUE, edgecolor="white", linewidth=0.2, depthshade=False)
    from app.services.data_loader import REFERENCE_COLOR
    for name, xs, ys, ls in traces:      # outside temperature, bright red, along the back
        ax.plot(xs.astype(float), np.full(len(xs), 1.02), ys, color=REFERENCE_COLOR, lw=1.1, ls=ls)
    ax.set_xlim(x.min(), x.max()); ax.set_ylim(-0.1, 1.1); _flat_y(ax)
    ax.xaxis.set_major_locator(mdates.DayLocator(interval=3 if (s.Timestamp.max() - s.Timestamp.min()).days > 10 else 1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    if unit:
        ax.set_zlabel(unit, fontsize=8, color=INK2, labelpad=3)
    _head(fig, 0.02, 0.985, title, 11)
    h = [Patch(color=BAND, label="Normal range (MA ± 2σ)")]
    h += ([Line2D([], [], color=c, lw=2.5, label=lab) for lab, c, _ in series] if series
          else [Line2D([], [], color="#5f6b77", lw=2, label="Value")])
    h += [
         Line2D([], [], marker="o", ls="", color=ORANGE, label=f"Upper extreme ({len(up)})"),
         Line2D([], [], marker="o", ls="", color=BLUE, label=f"Lower extreme ({len(lo)})")]
    h += [Line2D([], [], color=REFERENCE_COLOR, lw=2, ls=ls, label=name) for name, _, _, ls in traces]
    if cs.any():
        h.append(Patch(color=ORANGE, alpha=0.75, label="Confirmed shift"))
    _legend(fig, h, loc="upper left", ncol=3 if len(series) > 1 else 5, anchor=(0.015, 0.93))
    return _png(fig, "Pale orange = data gap. Orange strip on the floor = readings in a Confirmed/Materialized Shift.", dpi=130)


# ------------------------------------------------- chart explorer (on screen)
EXPLORER_STATES = {                      # same colours as chart_explorer.js
    "Extreme triggered": "#f59e0b",
    "Extreme/elevated": "#f97316",
    "Persistent": "#ef4444",
    "Confirmed/Materialized Shift": "#7c3aed",
    "Persistence ends": "#64748b",
}


def explorer_chart(rows: pd.DataFrame, title: str, subtitle: str = "", value_label: str = "Value",
                   show: dict | None = None, footer: str = "", outside_label: str = "") -> bytes:
    """3D picture of what the chart explorer shows (one view or one page):
    value ribbon, moving average, limits band and state-coloured extremes,
    honouring the explorer's Value / Moving avg / Limits / Extremes switches."""
    show = {"value": True, "ma": True, "limits": True, "extremes": True, **(show or {})}
    t = rows.copy()
    t["Timestamp"] = pd.to_datetime(t.get("Timestamp"), errors="coerce")
    for c in ("Value", "MovingAverage", "UpperLimit", "LowerLimit"):
        t[c] = pd.to_numeric(t[c], errors="coerce") if c in t.columns else np.nan
    is_dt = t["Timestamp"].notna().any()
    t = t[t["Timestamp"].notna()] if is_dt else t.reset_index(drop=True)
    if t.empty or t["Value"].notna().sum() == 0:
        raise ValueError("no readings to draw")
    x = _num(t["Timestamp"]) if is_dt else np.arange(len(t), dtype=float)
    v = t["Value"].to_numpy(float)
    n = len(t)

    lo = [np.nanmin(v)]; hi = [np.nanmax(v)]
    band = show["limits"] and t["UpperLimit"].notna().any()
    ma = show["ma"] and t["MovingAverage"].notna().any()
    if band:
        lo.append(np.nanmin(t["LowerLimit"])); hi.append(np.nanmax(t["UpperLimit"]))
    if ma:
        lo.append(np.nanmin(t["MovingAverage"])); hi.append(np.nanmax(t["MovingAverage"]))
    out = None
    if outside_label and "Outside" in t.columns:     # outside temperature from the file: bright red
        o = pd.to_numeric(t["Outside"], errors="coerce").interpolate(limit=8, limit_area="inside")
        if o.notna().sum() >= 2:
            out = o.to_numpy(float)
            lo.append(np.nanmin(out)); hi.append(np.nanmax(out))

    fig = plt.figure(figsize=(13, 6.6), dpi=150)
    ax = _ax3d(fig, (0.0, 0.03, 1.0, 0.82), aspect=(3.5, 0.9, 1.15), zoom=1.5)
    floor = _zlim(ax, min(lo), max(hi))
    if band:
        _band(ax, x, t["LowerLimit"], t["UpperLimit"], yb=1.0, color="#dbe5f7", alpha=0.75)
    if ma:
        ax.plot(x, np.full_like(x, 0.55), t["MovingAverage"].to_numpy(float), color="#16a34a", lw=1.2)
    if show["value"]:
        _ribbon(ax, x, v, depth=0.2, color="#2f6fed", floor=floor, y0=0.0)
    handles = []
    if show["value"]:
        handles.append(Line2D([], [], color="#2f6fed", lw=2, label=value_label))
    if ma:
        handles.append(Line2D([], [], color="#16a34a", lw=2, label="Moving avg"))
    if band:
        handles.append(Patch(color="#dbe5f7", label="Limits (normal range)"))
    if out is not None:
        from app.services.data_loader import REFERENCE_COLOR
        ax.plot(x, np.full(n, 1.02), out, color=REFERENCE_COLOR, lw=1.6, zorder=6)
        handles.append(Line2D([], [], color=REFERENCE_COLOR, lw=2, label=outside_label))
    if show["extremes"] and "State" in t.columns:
        size = 30 if n <= 300 else 16 if n <= 2000 else 9
        for state, color in EXPLORER_STATES.items():
            if state == "Persistence ends":
                continue
            m = (t["State"] == state).to_numpy()
            if m.any():
                ax.scatter(x[m], np.zeros(m.sum()), v[m], color=color, s=size, edgecolor="white",
                           linewidth=0.3, depthshade=False)
                handles.append(Line2D([], [], marker="o", ls="", color=color, label=state))
    span = (x.max() - x.min()) if n > 1 else 1
    ax.set_xlim(x.min() - span * 0.005, x.max() + span * 0.005); ax.set_ylim(-0.1, 1.1); _flat_y(ax)
    if is_dt:
        _date_axis(ax, x, "%b %d %H:%M" if span < 3 else None)
    ax.set_zlabel(value_label, fontsize=9, color=INK2, labelpad=6)
    _head(fig, 0.015, 0.995, title, 13)
    if subtitle:
        fig.text(0.015, 0.948, subtitle, fontsize=9, color=INK2, ha="left", va="top")
    if handles:
        _legend(fig, handles, loc="upper left", ncol=min(len(handles), 6), anchor=(0.01, 0.915))
    return _png(fig, footer or None)
