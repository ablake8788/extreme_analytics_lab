"""Generated report (statistical) as Word and Excel files, like the AI report."""
import io

import pytest
from docx import Document
from openpyxl import load_workbook

from test_history_writer import ENV, _client, _upload, export_csv
from app.services.stat_report_files import build_docx, build_xlsx, parse_markdown, plain


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(tmp_path / "none.ini"))
    monkeypatch.setenv("APP_CONFIG", str(tmp_path / "none_shared.ini"))
    monkeypatch.setenv("APP_REPORTS_FOLDER", str(tmp_path / "reports_out"))


def _payload(token, **extra):
    body = {"token": token, "value_column": "AHU 1 (channel 0) [Fahrenheit]", "max_gap_minutes": 30}
    body.update(extra)
    return body


def test_word_and_excel_files_with_ai_style_names():
    c = _client()
    up = _upload(c)
    r = c.post("/api/report/files", json=_payload(up["token"], location="Warehouse Wh Overall Energy", units="°F",
                                                   file_base="La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx"))
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    names = [x["filename"] for x in d["reports"]]
    assert names == ["La_Z_Boy_Jensen_Beach_report_20260105-20260108.docx",
                     "La_Z_Boy_Jensen_Beach_report_20260105-20260108.xlsx"]
    assert d["base_name"] == "La_Z_Boy_Jensen_Beach_report_20260105-20260108"
    assert [x["kind"] for x in d["reports"]] == ["docx", "xlsx"]

    # served by the AI report endpoints: Save as / Download
    docx_resp = c.get(f"/api/ai-report/file/{d['reports'][0]['token']}")
    assert docx_resp.status_code == 200
    assert names[0] in docx_resp.headers["Content-Disposition"]
    doc = Document(io.BytesIO(docx_resp.data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "Results Analysis: AHU 1 (channel 0) [Fahrenheit]" in text
    assert "Source: Jensen_Beach_AHU1_test.csv" in text                 # the uploaded name, not the token
    assert "Warehouse Wh Overall Energy - Statistical report (°F)" in text
    for heading in ("1. Configuration", "2. Summary Statistics", "3. Findings", "4. Recommendations"):
        assert heading in text
    assert len(doc.tables) == 2 and doc.tables[0].cell(0, 0).text == "Parameter"
    assert doc.inline_shapes and len(doc.inline_shapes) == 1          # the chart

    xlsx_resp = c.get(f"/api/ai-report/file/{d['reports'][1]['token']}")
    wb = load_workbook(io.BytesIO(xlsx_resp.data))
    assert wb.sheetnames == ["Report", "Data"]
    rep = wb["Report"]
    col_a = [rep.cell(i, 1).value for i in range(1, rep.max_row + 1)]
    assert "3. Findings" in col_a and "4. Recommendations" in col_a and "Max time gap" in col_a
    assert len(rep._images) == 1
    data = wb["Data"]
    assert data.cell(1, 1).value == "Timestamp" and data.cell(1, 2).value == "Value"
    assert data.max_row == 299 + 1                                      # kept readings + header


def test_single_format_and_no_data_tab():
    c = _client()
    up = _upload(c)
    d = c.post("/api/report/files", json=_payload(up["token"], format="xlsx", include_data="0")).get_json()
    assert [x["kind"] for x in d["reports"]] == ["xlsx"]
    # no file_base sent: the uploaded file's own name is used
    assert d["reports"][0]["filename"] == "Jensen_Beach_AHU1_test_report_20260105-20260108.xlsx"
    wb = load_workbook(io.BytesIO(c.get(f"/api/ai-report/file/{d['reports'][0]['token']}").data))
    assert wb.sheetnames == ["Report"]
    d = c.post("/api/report/files", json=_payload(up["token"], format="docx")).get_json()
    assert [x["kind"] for x in d["reports"]] == ["docx"]
    assert c.post("/api/report/files", json=_payload(up["token"], format="pdf")).status_code == 400


def test_report_endpoint_gives_the_base_name_for_chart_and_markdown():
    c = _client()
    up = _upload(c)
    d = c.post("/api/report", json=_payload(up["token"], location="Sales floor 2")).get_json()
    assert d["base_name"] == "Jensen_Beach_AHU1_test_report_20260105-20260108" and d["markdown"].startswith("# Results Analysis")
    assert d["file_base"] == "Jensen_Beach_AHU1_test" and d["period"] == "20260105-20260108"


def test_report_files_can_be_saved_to_history(monkeypatch):
    from app.services import history_writer as hw
    from app.services.history_db import HistorySettings
    from history_fakes import FakeDb
    db = FakeDb()
    st = HistorySettings(enabled=True, server="x", background=False, auto_save=False)
    monkeypatch.setattr(hw, "_settings", lambda: st)
    monkeypatch.setattr(hw, "_connect", db.connect)
    c = _client()
    up = _upload(c)
    run = c.post("/api/history/save-analysis", json=_payload(up["token"])).get_json()["history"]["run_id"]
    d = c.post("/api/report/files", json=_payload(up["token"], location="Warehouse")).get_json()
    for i, rep in enumerate(d["reports"], start=1):
        r = c.post("/api/history/save-report", json={"token": rep["token"], "run_id": run})
        assert r.status_code == 200 and r.get_json()["history"]["report_ids"] == [i]
    saved = db.rows("ta.Report")
    assert [x["FileName"] for x in saved] == [x["filename"] for x in d["reports"]]
    assert saved[0]["AISource"] == "built-in" and saved[0]["AINote"] == "Statistical report (no AI)"


def test_markdown_parser():
    md = "# T\n### Source: `f.csv`\n*note*\n---\n## 1. A\n| P | V |\n|---|---|\n| a | **1** |\n![c](chart.png)\n- one\n"
    kinds = [b[0] for b in parse_markdown(md)]
    assert kinds == ["title", "subtitle", "note", "rule", "h2", "table", "chart", "bullet"]
    assert plain("**x** and `y`") == "x and y"
    assert build_docx(md, None)[:2] == b"PK" and build_xlsx(md, None)[:2] == b"PK"


def test_file_base_rule():
    from app.routes.ai_report import file_base, report_filename
    assert file_base("La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx") == "La_Z_Boy_Jensen_Beach"
    assert file_base("La_Z_Boy_Jensen_Beach_results_20250801-20250925.xlsx") == "La_Z_Boy_Jensen_Beach"
    assert file_base("La_Z_Boy_Jensen_Beach_extreme_listing_extremes_20250801-20250925.xlsx") == "La_Z_Boy_Jensen_Beach"
    assert file_base("Sales floor 2 - AHU 1 2025-02-01 to 2025-02-11 (live)") == "Sales_floor_2_AHU_1"
    assert file_base("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123.csv") == "ABCDEFGHIJKLMNOPQRSTUVWX" and file_base("") == "data"
    f = {"period_start": "2025-08-01 00:00", "period_end": "2025-09-25 11:14"}
    assert report_filename("anything", f, "La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx") == \
        "La_Z_Boy_Jensen_Beach_AI_20250801-20250925.docx"


def test_ai_report_named_after_the_source_file():
    import pandas as pd
    c = _client()
    up = _upload(c)
    rows = c.post("/api/analyze", json=_payload(up["token"])).get_json()["rows"]
    csv = pd.DataFrame(rows).to_csv(index=False)
    r = c.post("/api/ai-report", data={"file": (io.BytesIO(csv.encode()), "res.csv"), "location": "AHU 1", "format": "both",
                                       "file_base": "La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx"},
               content_type="multipart/form-data")
    assert [x["filename"] for x in r.get_json()["reports"]] == [
        "La_Z_Boy_Jensen_Beach_AI_20260105-20260108.docx", "La_Z_Boy_Jensen_Beach_AI_20260105-20260108.xlsx"]
