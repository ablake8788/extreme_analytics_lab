"""
qa_report.py - Word document of the "Ask AI about this analysis" questions and their answers.

Built for the Open in Word / Save as... / Download / Print / Email buttons under the Ask box
(POST /api/ask-report). Same look as the trends report; the answers are the ones shown on
the page (OpenAI from the calculated facts, or the built-in answer).
"""
from __future__ import annotations

from datetime import datetime

from app.services.app_evaluation import _build_info
from app.services.report_docx import MUTED, Builder, _bottom_rule, _run


def build_qa_report(qa: list, *, location: str = "", units: str = "", source_name: str = "",
                    value_column: str = "Value", period: tuple = ("", ""), series: list | None = None) -> bytes:
    qa = [x for x in (qa or []) if isinstance(x, dict) and str(x.get("question") or "").strip()]
    loc = location or value_column
    u = units or ""
    B = Builder()
    B.p("Titanium Analytics", size=11, color=MUTED)
    title = B.doc.add_paragraph()
    _run(title, "Questions and Answers", bold=True, size=20)
    _run(title, "\nAsk AI about this analysis", size=12, color=MUTED)
    info = _build_info()
    sub = B.p(f"{loc}{f' ({u})' if u else ''}  |  {str(period[0])[:10]} to {str(period[1])[:10]}"
              + (f"  |  {info}" if info else ""), size=10, color=MUTED)
    _bottom_rule(sub)
    B.footer(f"Questions and answers  |  {loc}")

    rows = [["Source", source_name or "Current analysis"], ["Series", value_column],
            ["Period", f"{str(period[0])[:19]} to {str(period[1])[:19]}"],
            ["Questions", f"{len(qa)} asked"], ["Created", datetime.now().strftime("%Y-%m-%d %H:%M")]]
    for k, g in enumerate(series or [], 1):
        sid = str(g.get("sensor_id") or "")
        rows.append([f"Sensor {k}", f"{g.get('group') or '-'}"
                     + (f" · SensorID {sid}" if sid and not sid.endswith("IDs") else (f" · {sid}" if sid else ""))])
    B.kv(rows)

    B.h1("Questions and answers")
    if not qa:
        B.p("No questions were asked.")
    else:
        B.p("Answers come from the calculated facts of this analysis only; numbers that are not in the facts are removed.",
            size=9.5, color=MUTED, italic=True)
    for i, x in enumerate(qa, 1):
        q = B.doc.add_paragraph()
        _run(q, f"Q{i}. ", bold=True, size=11)
        _run(q, str(x.get("question", "")).strip(), bold=True, size=11)
        for line in str(x.get("answer") or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("- "):
                B.bullet(line[2:])
            else:
                B.p(line)
        src = str(x.get("source") or "")
        B.p(f"Answered by {x.get('model') or 'OpenAI'} from the calculated facts" if src == "openai" else "Built-in answer",
            size=8.5, color=MUTED, italic=True)
    return B.bytes()
