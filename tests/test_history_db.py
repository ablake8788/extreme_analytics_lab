"""Settings and connection string for the history database (no SQL Server needed)."""
import pytest

from app.services import history_db as h
from app.services.history_db import HistoryDbError, HistorySettings, connection_string, masked, pick_driver


def test_windows_auth_string():
    s = HistorySettings(server=r".\SQLEXPRESS", database="PBI_Projects")
    cs = connection_string(s, "ODBC Driver 18 for SQL Server")
    assert "Driver={ODBC Driver 18 for SQL Server}" in cs
    assert r"Server={.\SQLEXPRESS}" in cs and "Database={PBI_Projects}" in cs
    assert "Trusted_Connection=yes" in cs and "UID" not in cs
    assert "Encrypt=yes" in cs and "TrustServerCertificate=yes" in cs


def test_sql_auth_masks_password():
    s = HistorySettings(server="localhost", auth="sql", username="tal", password="ab;c}d")
    cs = connection_string(s, "ODBC Driver 17 for SQL Server")
    assert "PWD={ab;c}}d}" in cs
    assert "ab;c" not in masked(cs) and "PWD=***" in masked(cs)


def test_dsn_string():
    cs = connection_string(HistorySettings(dsn="TAL History"), None)
    assert cs.startswith("DSN={TAL History};") and "Driver" not in cs


def test_pick_driver():
    s = HistorySettings(server="x")
    assert pick_driver(s, ["SQL Server", "ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server"]) \
        == "ODBC Driver 18 for SQL Server"
    with pytest.raises(HistoryDbError):
        pick_driver(s, ["SQL Server"])
    with pytest.raises(HistoryDbError):
        pick_driver(HistorySettings(server="x", driver="ODBC Driver 18 for SQL Server"), ["SQL Server"])


def test_missing():
    assert HistorySettings().missing() == ["[history] server (or dsn)"]
    assert HistorySettings(server="x", auth="sql").missing() == ["[history] username", "[history] password"]
    assert HistorySettings(server="x").missing() == []


def test_settings_from_ini(monkeypatch, tmp_path):
    import configparser
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string("[history]\nserver = .\\SQLEXPRESS\ndatabase = PBI_Projects\nauth = windows\nenabled = true\n")
    monkeypatch.setattr(h, "_read_ini", lambda: cp)
    for k in ("TAL_HISTORY_SERVER", "TAL_HISTORY_DATABASE", "TAL_HISTORY_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    s = h.load_history_settings()
    assert s.server == r".\SQLEXPRESS" and s.database == "PBI_Projects" and s.enabled and s.auth == "windows"
    monkeypatch.setenv("TAL_HISTORY_SERVER", "otherhost")
    assert h.load_history_settings().server == "otherhost"
