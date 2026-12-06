"""
history_db.py - connection to the report history database (SQL Server) via pyodbc.

Schema: database/tables/titanium_analytics_history.sql (schemas ta and stg).
Settings: section [history] in config.ini (names only) and config.local.ini
(server, user, password - private). Environment variables override both:
TAL_HISTORY_SERVER, TAL_HISTORY_DATABASE, TAL_HISTORY_USER, TAL_HISTORY_PASSWORD.

Two ways to connect:
  dsn = <name>          an ODBC data source made in "ODBC Data Sources (64-bit)"
  server + driver       a direct connection string (no DSN needed)
Sign-in: auth = windows (Trusted_Connection) or auth = sql (username + password).

Check with:  .venv\\Scripts\\python.exe tools\\check_sqlserver.py
"""
from __future__ import annotations

from dataclasses import dataclass

from app.server_settings import _read_ini, _truthy, get_setting

PREFERRED_DRIVERS = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")


class HistoryDbError(RuntimeError):
    """A message that is safe to show (no passwords)."""


@dataclass
class HistorySettings:
    enabled: bool = False
    dsn: str = ""
    server: str = ""
    database: str = "PBI_Projects"
    driver: str = ""                 # empty = newest installed of PREFERRED_DRIVERS
    auth: str = "windows"            # windows | sql
    username: str = ""
    password: str = ""
    encrypt: bool = True
    trust_server_certificate: bool = True   # local server with its own certificate
    timeout_seconds: int = 15
    auto_save: bool = False          # False = save only when "Save to history" is clicked
    background: bool = True          # save results in a background thread (the page does not wait)
    default_site: str = "Uploaded files"   # site for uploaded files whose sensor is not known yet

    @property
    def configured(self) -> bool:
        return bool(self.dsn or self.server)

    def missing(self) -> list[str]:
        out = []
        if not self.configured:
            out.append("[history] server (or dsn)")
        if self.auth == "sql" and not self.username:
            out.append("[history] username")
        if self.auth == "sql" and not self.password:
            out.append("[history] password")
        return out


def load_history_settings() -> HistorySettings:
    ini = _read_ini()
    g = lambda env, key, default="": get_setting(env, "history", key, default, ini)  # noqa: E731
    auth = str(g(None, "auth", "windows")).strip().lower()
    if auth not in ("windows", "sql"):
        raise HistoryDbError("[history] auth must be 'windows' or 'sql'.")
    try:
        timeout = int(g(None, "timeout_seconds", "15"))
    except ValueError:
        timeout = 15
    return HistorySettings(
        enabled=_truthy(g("TAL_HISTORY_ENABLED", "enabled", None), False),
        dsn=g(None, "dsn"),
        server=g("TAL_HISTORY_SERVER", "server"),
        database=g("TAL_HISTORY_DATABASE", "database", "PBI_Projects"),
        driver=g(None, "driver"),
        auth=auth,
        username=g("TAL_HISTORY_USER", "username"),
        password=g("TAL_HISTORY_PASSWORD", "password"),
        encrypt=_truthy(g(None, "encrypt", None), True),
        trust_server_certificate=_truthy(g(None, "trust_server_certificate", None), True),
        timeout_seconds=timeout,
        auto_save=_truthy(g(None, "auto_save", None), False),
        background=_truthy(g(None, "background", None), True),
        default_site=g(None, "default_site", "Uploaded files")[:100],
    )


def _brace(value: str) -> str:
    """ODBC value in braces (handles ; and } in names and passwords)."""
    return "{" + str(value).replace("}", "}}") + "}"


def pick_driver(s: HistorySettings, installed: list[str]) -> str:
    if s.driver:
        if s.driver not in installed:
            raise HistoryDbError(f"ODBC driver '{s.driver}' is not installed. Installed: "
                                 + (", ".join(installed) or "none"))
        return s.driver
    for name in PREFERRED_DRIVERS:
        if name in installed:
            return name
    raise HistoryDbError("No Microsoft ODBC Driver 17/18 for SQL Server is installed. "
                         "Install 'ODBC Driver 18 for SQL Server' (x64) from Microsoft.")


def connection_string(s: HistorySettings, driver: str | None = None) -> str:
    parts = []
    if s.dsn:
        parts.append(f"DSN={_brace(s.dsn)}")
        if driver:
            parts.append(f"Driver={_brace(driver)}")
    else:
        parts += [f"Driver={_brace(driver)}", f"Server={_brace(s.server)}"]
    if s.database:
        parts.append(f"Database={_brace(s.database)}")
    if s.auth == "windows":
        parts.append("Trusted_Connection=yes")
    else:
        parts += [f"UID={_brace(s.username)}", f"PWD={_brace(s.password)}"]
    parts.append(f"Encrypt={'yes' if s.encrypt else 'no'}")
    if s.trust_server_certificate:
        parts.append("TrustServerCertificate=yes")
    parts.append("APP=Extreme Analytics Lab")
    return ";".join(parts) + ";"


def masked(conn_str: str) -> str:
    import re
    return re.sub(r"PWD=\{(?:[^}]|\}\})*\}", "PWD=***", conn_str)


def connect(s: HistorySettings | None = None):
    s = s or load_history_settings()
    if s.missing():
        raise HistoryDbError("History database is not configured: add " + ", ".join(s.missing())
                             + " to config.local.ini.")
    try:
        import pyodbc
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise HistoryDbError("pyodbc is not installed: .venv\\Scripts\\python.exe -m pip install pyodbc") from exc
    driver = None if s.dsn else pick_driver(s, pyodbc.drivers())
    try:
        return pyodbc.connect(connection_string(s, driver), timeout=s.timeout_seconds, autocommit=False)
    except pyodbc.Error as exc:
        msg = str(exc.args[-1] if exc.args else exc).replace(s.password, "***") if s.password else str(exc)
        raise HistoryDbError(f"Could not connect to SQL Server: {msg[:300]}") from exc
