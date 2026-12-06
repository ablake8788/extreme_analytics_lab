"""
ask_ai.py - "Ask AI about this analysis": answers a question in plain language
from the calculated facts (results_facts + trend_insights + engine summary).

The model only reads the facts (a few pages), never the raw readings. Same
guardrails as the AI report: sentences with a number that is not in the facts
are removed, causes are hypotheses. Without an API key a short built-in answer
lists the main signals.
"""
from __future__ import annotations

import json
import re

from app.services.report_ai import OPENAI_URL, AIReportError, _ok, allowed_numbers

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

ASK_PROMPT = """You answer questions about a building sensor analysis for Titanium Analytics.
You receive FACTS (JSON) calculated by a deterministic analysis engine: the engine summary,
the typical daily cycle and abnormalities, and TRENDS (monthly figures, a next-day expected
range, early warnings and signals). When the file has an outside temperature, FACTS.facts.outside_temperature
holds its coverage, the gap between outside and the measured value (overall, by hour, day vs night),
how closely the value follows it, extremes on the hottest and coolest readings, and the outside
temperature during each abnormality - use it for questions about weather or outside temperature,
and say plainly when its coverage is too low to conclude anything.

Rules:
1. Use only numbers, dates and times that appear in FACTS. Never calculate or estimate a new number.
2. Never state a cause as fact; write causes as "a hypothesis to check".
3. If FACTS do not contain the answer, say so in one sentence and say which analysis or data would answer it.
4. Plain English for a building manager. At most 150 words. Short paragraphs or bullets starting with "- ".
5. Answer only the question; do not repeat it."""


def _builtin(question: str, facts: dict, note: str) -> dict:
    t = facts.get("trends") or {}
    sig = t.get("signals") or []
    f = facts.get("facts") or {}
    if f.get("outside_temperature") and re.search(r"outside|outdoor|weather|ambient|gap", question, re.I):
        from app.services.report_ai import outside_bullets
        lines = ["AI answers are not available (" + note + "). What the analysis shows about the outside temperature:"]
        lines += [f"- {b}" for b in outside_bullets(dict(f, units=facts.get("units", "")))]
        return {"answer": "\n".join(lines), "source": "built-in", "removed": 0, "note": note}
    lines = ["AI answers are not available (" + note + "). Main signals from the analysis:"]
    lines += [f"- {s['title']}: {s['text']}" for s in sig[:5]] or ["- No trend signals were found."]
    s = facts.get("engine_summary") or {}
    if s:
        lines.append(f"- Extreme readings: {s.get('extreme_periods')}; Confirmed/Materialized Shift: {s.get('confirmed_shift_periods')}.")
    return {"answer": "\n".join(lines), "source": "built-in", "removed": 0, "note": note}


def ask(question: str, facts: dict, api_key: str = "", model: str = "", timeout: float = 60) -> dict:
    question = (question or "").strip()[:500]
    if not question:
        return {"answer": "Type a question first.", "source": "built-in", "removed": 0, "note": ""}
    if not api_key:
        return _builtin(question, facts, "no OpenAI API key is set ([openai] api_key in config.local.ini)")
    if requests is None:
        return _builtin(question, facts, "the requests package is not installed")
    payload = {"model": model, "temperature": 0.2,
               "messages": [{"role": "system", "content": ASK_PROMPT},
                            {"role": "user", "content": "FACTS (JSON):\n" + json.dumps(facts, ensure_ascii=False, default=str)
                             + "\n\nQUESTION:\n" + question}]}
    try:
        from app.services.report_ai import openai_429_reason, post_openai
        r = post_openai(payload, api_key, timeout)
        if r.status_code == 401:
            raise AIReportError("OpenAI rejected the API key")
        if r.status_code == 429:
            raise AIReportError(openai_429_reason(r)[0])
        if r.status_code >= 400:
            raise AIReportError(f"OpenAI returned HTTP {r.status_code}")
        text = r.json()["choices"][0]["message"]["content"].strip()
    except AIReportError as exc:
        return _builtin(question, facts, str(exc))
    except Exception as exc:  # noqa: BLE001
        return _builtin(question, facts, f"could not reach OpenAI ({exc.__class__.__name__})")
    allowed = allowed_numbers(facts, "")
    kept, removed = [], 0
    for line in text.splitlines():
        parts = re.split(r"(?<=[.!?])\s+", line)
        good = [p for p in parts if _ok(p, allowed)]
        removed += len(parts) - len(good)
        if good:
            kept.append(" ".join(good))
        elif not line.strip():
            kept.append("")
    note = f"{removed} sentence(s) with numbers not in the analysis were removed." if removed else ""
    return {"answer": "\n".join(kept).strip() or "No answer could be given from the analysis facts.",
            "source": "openai", "model": model, "removed": removed, "note": note}
