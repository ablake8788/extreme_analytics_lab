"""
result_cache.py - large "All sensors" results, one sensor at a time.

An analysis of many sensors (e.g. 40 sensors x 12,600 readings = 500,000 rows) is
too big to send to the browser in one piece: hundreds of MB of JSON, parsed by
every panel, and a table and chart of half a million points. /api/analyze keeps
such a result here and sends the summary of every sensor plus the readings of ONE
sensor; /api/analyze/view sends the readings of another sensor when it is picked.

The last few results are kept in memory (oldest dropped first).
"""
from __future__ import annotations

import threading
import uuid
from collections import OrderedDict

import pandas as pd

CACHE_SIZE = 3

_LOCK = threading.Lock()
_RESULTS: "OrderedDict[str, dict]" = OrderedDict()


def put(table: pd.DataFrame, summary: dict, extras: dict | None, categories: list,
        gaps: dict | None, removed: list) -> str:
    """Keeps one large result; returns its id."""
    groups = summary.get("groups") or []
    series = summary.get("series") or []
    blocks, at = [], 0
    for g in groups:
        n = int(g.get("row_count") or 0)
        blocks.append((at, at + n))
        at += n
    if at != len(table):                        # not split by sensor: one block
        blocks = [(0, len(table))]
    rid = uuid.uuid4().hex
    entry = {"table": table, "summary": summary, "groups": groups, "series": series, "blocks": blocks,
             "extras": {c: v for c, v in (extras or {}).items() if len(v) == len(table)},
             "categories": list(categories or []), "gaps": gaps, "removed": list(removed or [])}
    with _LOCK:
        _RESULTS[rid] = entry
        while len(_RESULTS) > CACHE_SIZE:
            _RESULTS.popitem(last=False)
    return rid


def get(rid: str) -> dict | None:
    with _LOCK:
        entry = _RESULTS.get(rid or "")
        if entry is not None:
            _RESULTS.move_to_end(rid)
        return entry


def clear() -> None:
    with _LOCK:
        _RESULTS.clear()


def overview(entry: dict) -> list:
    """One line per sensor for the "All sensors" table."""
    keys = ("extreme_periods", "persistent_periods", "confirmed_shift_periods", "material_extreme_periods",
            "abnormal_change_periods", "material_change_periods", "skipped_readings")
    out = []
    for k, (a, b) in enumerate(entry["blocks"]):
        g = entry["groups"][k] if k < len(entry["groups"]) else {}
        s = g.get("summary") or {}
        ser = entry["series"][k] if k < len(entry["series"]) else {}
        line = {"index": k, "group": ser.get("group") or g.get("group") or f"Series {k + 1}",
                "sensor_id": ser.get("sensor_id") or "", "row_count": b - a,
                "max_abs_zscore": s.get("max_abs_zscore")}
        line.update({key: int(s.get(key) or 0) for key in keys})
        out.append(line)
    return out


def _matches(row: dict, sensor_id: str, label: str) -> bool:
    vals = {str(v) for v in row.values() if isinstance(v, str)}
    return (sensor_id and sensor_id in vals) or (not sensor_id and label in vals)


def view_parts(entry: dict, k: int):
    """(table, extras, summary, gaps, removed) of sensor k."""
    blocks = entry["blocks"]
    if not 0 <= k < len(blocks):
        raise IndexError(f"There is no sensor number {k + 1} in this result ({len(blocks)} sensors).")
    a, b = blocks[k]
    table = entry["table"].iloc[a:b].reset_index(drop=True)
    extras = {c: v[a:b] for c, v in entry["extras"].items()}
    g = entry["groups"][k] if k < len(entry["groups"]) else {}
    ser = entry["series"][k] if k < len(entry["series"]) else {}
    summary = dict(g.get("summary") or entry["summary"])
    summary.pop("groups", None)
    summary["series"] = [ser] if ser else []
    sid, label = str(ser.get("sensor_id") or ""), str(ser.get("group") or g.get("group") or "")
    removed = [r for r in entry["removed"] if _matches(r, sid, label)] if len(blocks) > 1 else entry["removed"]
    gaps = entry["gaps"]
    if gaps and len(blocks) > 1:
        items = [it for it in gaps.get("items") or [] if _matches(it, sid, label)]
        gaps = dict(gaps, items=items) if items else None
    return table, extras, summary, gaps, removed
