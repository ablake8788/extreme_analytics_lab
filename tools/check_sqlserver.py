"""
check_sqlserver.py - checks the ODBC driver, the [history] settings and the
connection to the report history database (SQL Server).

  .venv\\Scripts\\python.exe tools\\check_sqlserver.py

Reads the same settings as the app, never prints the password and only runs
SELECT queries.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.history_db import (  # noqa: E402
    PREFERRED_DRIVERS, HistoryDbError, connect, connection_string, load_history_settings, masked, pick_driver)

EXPECTED = {("stg", "USER_TABLE"): 2, ("ta", "USER_TABLE"): 10, ("ta", "VIEW"): 4, ("ta", "SQL_STORED_PROCEDURE"): 2}


def main() -> int:
    print("== 1. pyodbc ==")
    try:
        import pyodbc
    except ImportError:
        print("  FAIL pyodbc is not installed:  .venv\\Scripts\\python.exe -m pip install pyodbc")
        return 1
    print(f"  OK  pyodbc {pyodbc.version}")

    print("\n== 2. ODBC drivers installed (64-bit) ==")
    installed = pyodbc.drivers()
    for d in installed:
        mark = "  <- SQL Server driver" if d in PREFERRED_DRIVERS else ""
        print(f"      {d}{mark}")
    if not any(d in PREFERRED_DRIVERS for d in installed):
        print("  FAIL no 'ODBC Driver 17/18 for SQL Server' - install ODBC Driver 18 (x64) from Microsoft")

    print("\n== 3. ODBC data sources (DSN) ==")
    try:
        dsns = pyodbc.dataSources()
        for name, drv in sorted(dsns.items()):
            print(f"      {name:<30} {drv}")
        if not dsns:
            print("      (none - not needed when [history] server is set)")
    except pyodbc.Error:
        print("      (could not list)")

    print("\n== 4. Settings [history] (config.ini -> config.local.ini -> environment) ==")
    try:
        s = load_history_settings()
    except HistoryDbError as exc:
        print(f"  FAIL {exc}")
        return 1
    print(f"  enabled  : {s.enabled}")
    print(f"  dsn      : {s.dsn or '(none)'}")
    print(f"  server   : {s.server or ('(from DSN)' if s.dsn else 'MISSING')}")
    print(f"  database : {s.database}")
    print(f"  auth     : {s.auth}" + (f"   user: {s.username or 'MISSING'}   password: "
                                       f"{'set' if s.password else 'MISSING'}" if s.auth == 'sql' else ""))
    if s.missing():
        print("  FAIL missing: " + ", ".join(s.missing()))
        return 1
    try:
        drv = None if s.dsn else pick_driver(s, installed)
        print(f"  driver   : {drv or '(from DSN)'}")
        print(f"  string   : {masked(connection_string(s, drv))}")
    except HistoryDbError as exc:
        print(f"  FAIL {exc}")
        return 1

    print("\n== 5. Connection ==")
    try:
        cn = connect(s)
    except HistoryDbError as exc:
        print(f"  FAIL {exc}")
        return 1
    ok = True
    with cn:
        cur = cn.cursor()
        server, db, login, ver = cur.execute(
            "SELECT @@SERVERNAME, DB_NAME(), SUSER_SNAME(), CAST(SERVERPROPERTY('ProductVersion') AS varchar(30))").fetchone()
        print(f"  OK  server {server}, database {db}, login {login}, SQL Server {ver}")
        major = int(str(ver).split(".")[0])
        if major < 13:
            ok = False
            print("  FAIL SQL Server 2016 (13.x) or newer is required")

        print("\n== 6. History schema (ta / stg) ==")
        rows = cur.execute("""
            SELECT s.name, o.type_desc, COUNT(*) FROM sys.objects o
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            WHERE s.name IN ('ta','stg') AND o.type IN ('U','V','P')
            GROUP BY s.name, o.type_desc""").fetchall()
        found = {(r[0], r[1]): r[2] for r in rows}
        schemas = [r[0] for r in cur.execute("SELECT name FROM sys.schemas WHERE name IN ('ta','stg')").fetchall()]
        print(f"      schemas: {', '.join(sorted(schemas)) or 'none'}")
        for key, want in EXPECTED.items():
            have = found.get(key, 0)
            flag = "OK  " if have == want else "MISS"
            ok &= have == want
            print(f"  {flag} {key[0]:<4} {key[1]:<22} {have} of {want}")
        cols = cur.execute("SELECT COL_LENGTH('ta.AnalysisRun', 'MaxGapMinutes'), "
                           "COL_LENGTH('ta.SourceFile', 'SourceType')").fetchone()
        if found.get(("ta", "USER_TABLE")) and not all(cols):
            ok = False
            print("  MISS version 1.1 columns (MaxGapMinutes, SourceType): run titanium_analytics_history.sql again")
        if found.get(("ta", "USER_TABLE")):
            site = cur.execute("SELECT COUNT(*) FROM ta.Site").fetchone()[0]
            runs = cur.execute("SELECT COUNT(*) FROM ta.AnalysisRun").fetchone()[0]
            print(f"      ta.Site rows: {site}   ta.AnalysisRun rows: {runs}")
        else:
            print("      tables missing: run database\\tables\\titanium_analytics_history.sql in this database")
        if s.enabled:
            print("      saving is ON  ([history] enabled = true): every analysis and report is saved")
        else:
            print("      saving is OFF - set [history] enabled = true in config.local.ini to save analyses")
    print("\n== Result: " + ("ALL OK ==" if ok else "see FAIL / MISS above =="))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
