"""POST /api/chart3d: the chart explorer's View 3D / Full page 3D buttons."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd
import pytest

from app import create_app

PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("APP_MODE", "local")
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def _rows(n=300):
    t = pd.date_range("2025-08-01", periods=n, freq="15min")
    v = 78 + np.sin(np.arange(n) / 8) * 3
    states = ["Normal"] * n
    states[50] = "Extreme triggered"; states[120] = "Persistent"; states[200] = "Confirmed/Materialized Shift"
    return [{"Timestamp": str(t[i]), "Value": float(v[i]), "MovingAverage": float(v[i] - 0.3),
             "UpperLimit": float(v[i] + 2), "LowerLimit": float(v[i] - 2), "State": states[i]} for i in range(n)]


def test_chart3d_returns_png(client):
    r = client.post("/api/chart3d", json={"rows": _rows(), "title": "AHU 1 - Extreme & Change Analysis (3D)",
                                          "subtitle": "Aug 01 to Aug 04", "value_label": "Temp",
                                          "show": {"value": True, "ma": True, "limits": True, "extremes": True}})
    assert r.status_code == 200 and r.mimetype == "image/png"
    assert r.data[:8] == PNG and len(r.data) > 10000


def test_chart3d_honours_switches(client):
    base = {"rows": _rows(), "title": "t"}
    a = client.post("/api/chart3d", json={**base, "show": {"ma": True, "limits": True}}).data
    b = client.post("/api/chart3d", json={**base, "show": {"ma": False, "limits": False}}).data
    assert a[:8] == PNG and b[:8] == PNG and a != b


def test_chart3d_rejects_empty_and_huge(client):
    assert client.post("/api/chart3d", json={"rows": []}).status_code == 400
    assert client.post("/api/chart3d", json={}).status_code == 400
    big = [{"Timestamp": "2025-01-01", "Value": 1}] * 60001
    assert client.post("/api/chart3d", json={"rows": big}).status_code == 400


def test_chart3d_bad_rows_give_a_message(client):
    r = client.post("/api/chart3d", json={"rows": [{"Timestamp": "x", "Value": None}]})
    assert r.status_code == 500 and "3D" in r.get_json()["error"]
