"""A tiny stand-in for SQL Server (pyodbc connection) for the history tests.

It understands exactly the statement shapes history_writer uses:
INSERT ... [OUTPUT INSERTED.<id>] VALUES (...), SELECT [TOP (1)] cols FROM t WHERE a = ? [AND b = ?],
DELETE FROM t WHERE a = ?, UPDATE (recorded), and EXEC of the two load procedures
(which copy staging rows into the typed tables like the real procedures do).
"""
from __future__ import annotations

import re

IDS = {"ta.Site": "SiteId", "ta.Sensor": "SensorId", "ta.SourceFile": "SourceFileId",
       "ta.AnalysisRun": "AnalysisRunId", "ta.ResultFile": "ResultFileId", "ta.Report": "ReportId",
       "ta.ReferenceDocument": "ReferenceDocumentId"}


class FakeDb:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {}
        self.next_id: dict[str, int] = {}
        self.updates: list[tuple] = []
        self.commits = 0
        self.connects = 0
        self.fail_on: str | None = None   # substring of a statement that raises
        self.v12 = True                   # schema 1.2 (outside temperature, sensor details)

    def rows(self, table):
        return self.tables.setdefault(table, [])

    def add(self, table, **row):
        idcol = IDS.get(table)
        if idcol and idcol not in row:
            n = self.next_id.get(table, 0) + 1
            self.next_id[table] = n
            row[idcol] = n
        elif idcol:
            self.next_id[table] = max(self.next_id.get(table, 0), row[idcol])
        self.rows(table).append(row)
        return row.get(idcol)

    def connect(self, settings=None):
        self.connects += 1
        return FakeConn(self)


class FakeConn:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return FakeCursor(self.db)

    def commit(self):
        self.db.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass


_INSERT = re.compile(r"INSERT INTO (\S+) \((.*?)\)(?: OUTPUT INSERTED\.(\w+))? VALUES \((.*)\)$", re.S)
_SELECT = re.compile(r"SELECT (?:TOP \(1\) )?(.*?) FROM (\S+) WHERE (.*?)(?: ORDER BY (\w+)(?: (DESC))?)?$", re.S)


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self._result: list = []
        self.fast_executemany = False

    def _check(self, sql):
        if self.db.fail_on and self.db.fail_on in sql:
            raise RuntimeError(f"fake failure on: {self.db.fail_on}")

    def execute(self, sql, *params):
        self._check(sql)
        sql = " ".join(sql.split())
        self._result = []
        if sql.startswith("SELECT COL_LENGTH("):
            self._result = [(8 if self.db.v12 else None,)]
            return self
        m = _INSERT.match(sql)
        if m:
            table, cols, out, values = m.groups()
            row, it = {}, iter(params)
            for c, v in zip([c.strip().strip("[]") for c in cols.split(",")], [v.strip() for v in values.split(",")]):
                row[c] = next(it) if v == "?" else v.strip("'")
            new_id = self.db.add(table, **row)
            if out:
                self._result = [(new_id,)]
            return self
        m = _SELECT.match(sql)
        if m:
            cols, table, where, order, desc = m.groups()
            conds = [c.split("=")[0].strip() for c in where.split(" AND ")]
            hits = [r for r in self.db.rows(table) if all(r.get(c) == p for c, p in zip(conds, params))]
            if order:
                hits = sorted(hits, key=lambda r: r.get(order), reverse=bool(desc))
            cols = [c.strip() for c in cols.split(",")]
            self._result = [tuple(1 if c == "1" else r.get(c) for c in cols) for r in hits[:1]]
            return self
        if sql.startswith("DELETE FROM"):
            table, col = re.match(r"DELETE FROM (\S+) WHERE (\w+) = \?", sql).groups()
            self.db.tables[table] = [r for r in self.db.rows(table) if r.get(col) != params[0]]
            return self
        if sql.startswith("UPDATE"):
            self.db.updates.append((sql, params))
            if "ta.AnalysisRun SET Status = 'Failed'" in sql:
                for r in self.db.rows("ta.AnalysisRun"):
                    if r["AnalysisRunId"] == params[0]:
                        r["Status"] = "Failed"
            return self
        if sql.startswith("EXEC ta.usp_LoadRawReadings"):
            sf = params[0]
            staged = [r for r in self.db.rows("stg.RawReading") if r["SourceFileId"] == sf]
            for r in staged:
                if r["DateText"] and r["ValueText"]:
                    self.db.add("ta.RawReading", **r)
            for f in self.db.rows("ta.SourceFile"):
                if f["SourceFileId"] == sf:
                    f["LoadStatus"] = "Loaded"
                    f["ReadingCount"] = len(staged)
            self.db.tables["stg.RawReading"] = [r for r in self.db.rows("stg.RawReading") if r["SourceFileId"] != sf]
            self._result = [(sf, len(staged), len(staged), 0)]
            return self
        if sql.startswith("EXEC ta.usp_LoadAnalysisResults"):
            rf = params[0]
            run = next(r["AnalysisRunId"] for r in self.db.rows("ta.ResultFile") if r["ResultFileId"] == rf)
            staged = [r for r in self.db.rows("stg.AnalysisResult") if r["ResultFileId"] == rf]
            for r in staged:
                self.db.add("ta.AnalysisResult", AnalysisRunId=run, **r)
            for r in self.db.rows("ta.AnalysisRun"):
                if r["AnalysisRunId"] == run:
                    r["Status"] = "ResultsLoaded"
                    r["ResultRowCount"] = len(staged)
            self.db.tables["stg.AnalysisResult"] = [r for r in self.db.rows("stg.AnalysisResult") if r["ResultFileId"] != rf]
            self._result = [(run, rf, len(staged), len(staged), 0)]
            return self
        raise AssertionError(f"FakeDb does not understand: {sql}")

    def executemany(self, sql, rows):
        for r in rows:
            self.execute(sql, *r)

    def fetchone(self):
        return self._result.pop(0) if self._result else None

    def fetchall(self):
        out, self._result = self._result, []
        return out

    def nextset(self):
        return False
