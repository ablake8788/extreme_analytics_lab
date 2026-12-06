"""Reset button: /api/reset deletes this browser's upload; the page loads reset.js."""
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ("APP_MODE", "APP_PASSWORD", "APP_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_CONFIG_LOCAL", str(tmp_path / "none.ini"))
    from app.config import Config
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path / "uploads")
    (tmp_path / "uploads").mkdir()
    yield


def _upload(client):
    csv = "Timestamp,Value\n" + "\n".join(f"2025-08-01 00:{m:02d}:00,{70 + m % 5}" for m in range(40))
    r = client.post("/api/upload", data={"file": (io.BytesIO(csv.encode()), "data.csv")}, content_type="multipart/form-data")
    assert r.status_code == 200
    return r.get_json()["token"]


def test_reset_deletes_the_upload(tmp_path):
    from app import create_app
    c = create_app().test_client()
    token = _upload(c)
    assert (tmp_path / "uploads" / token).exists()
    r = c.post("/api/reset", json={"token": token})
    assert r.status_code == 200 and r.get_json() == {"reset": True, "removed": [token]}
    assert not (tmp_path / "uploads" / token).exists()


def test_reset_is_safe_without_or_with_bad_token(tmp_path):
    from app import create_app
    c = create_app().test_client()
    keep = _upload(c)
    for body in ({}, {"token": None}, {"token": "../config.ini"}, {"token": "doesnotexist.csv"}):
        r = c.post("/api/reset", json=body)
        assert r.status_code == 200 and r.get_json()["removed"] == []
    assert (tmp_path / "uploads" / keep).exists()          # other uploads are never touched


def test_page_has_reset_button_script():
    from app import create_app
    page = create_app().test_client().get("/").data.decode()
    assert "js/reset.js" in page


def test_reset_needs_sign_in_in_server_mode(monkeypatch):
    from app import create_app
    monkeypatch.setenv("APP_MODE", "server")
    monkeypatch.setenv("APP_PASSWORD", "pw")
    monkeypatch.setenv("APP_SECRET_KEY", "k" * 32)
    assert create_app().test_client().post("/api/reset", json={}).status_code == 401
