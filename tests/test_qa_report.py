"""Ask about this analysis: the questions and answers as a Word file (Open in Word / Save as... /
Download / Print / Email buttons under the Ask box)."""
import io

from docx import Document

from app.services.qa_report import build_qa_report


def test_document_holds_every_question_and_answer():
    qa = [{"question": "Which months look worst?", "answer": "January.\n- 41% extreme\n- stuck 6 h", "source": "openai", "model": "gpt-4.1"},
          {"question": "Is the unit getting worse?", "answer": "No clear trend.", "source": "built-in"},
          {"question": "  ", "answer": "dropped"}]
    blob = build_qa_report(qa, location="La-Z-Boy", units="°F", source_name="AHU1.xlsx", value_column="AHU 1 [Fahrenheit]",
                           period=("2025-02-01 00:00:00", "2026-10-08 23:45:00"),
                           series=[{"group": "La-Z-Boy Pickerington", "sensor_id": "FFEF4075"}])
    text = "\n".join(p.text for p in Document(io.BytesIO(blob)).paragraphs)
    cells = " ".join(c.text for t in Document(io.BytesIO(blob)).tables for r in t.rows for c in r.cells)
    assert "Q1. Which months look worst?" in text and "Q2. Is the unit getting worse?" in text and "Q3" not in text
    assert "41% extreme" in text and "Answered by gpt-4.1" in text and "Built-in answer" in text
    assert "2 asked" in cells and "SensorID FFEF4075" in cells and "AHU1.xlsx" in cells


def test_route_builds_and_serves_the_file(tmp_path):
    from app import create_app
    p = tmp_path / "s.csv"
    p.write_text("Timestamp,Value\n" + "".join(f"2025-01-{1 + h // 24:02d} {h % 24:02d}:00,{70 + (h % 7)}\n" for h in range(200)))
    c = create_app().test_client()
    with open(p, "rb") as f:
        up = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "AHU1.csv")}, content_type="multipart/form-data").get_json()
    base = {"token": up["token"], "timestamp_column": "Timestamp", "value_column": "Value", "window": 12}
    assert c.post("/api/ask-report", json=dict(base, qa=[])).status_code == 400
    d = c.post("/api/ask-report", json=dict(base, qa=[{"question": "Why?", "answer": "Because.", "source": "built-in"}],
                                             file_base="AHU1")).get_json()
    r = d["reports"][0]
    assert r["filename"].startswith("AHU1_questions_2025") and r["filename"].endswith(".docx")
    f = c.get(f"/api/ai-report/file/{r['token']}")
    assert f.status_code == 200 and f.data[:2] == b"PK" and "Q1. Why?" in "\n".join(x.text for x in Document(io.BytesIO(f.data)).paragraphs)
    assert c.get(f"/api/ai-report/print/{r['token']}").status_code == 200
