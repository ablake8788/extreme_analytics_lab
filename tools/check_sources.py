"""
check_sources.py - connection check for the Live system data source.
Run it after filling [influx] and [scylla] in config.local.ini:

  .venv\\Scripts\\python.exe tools\\check_sources.py

It reads the same settings as the app, never prints tokens or passwords,
and only runs SELECT / read queries.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.sources import InfluxReadings, ScyllaMetadata, SourceError, load_source_settings  # noqa: E402


def mask(v: str) -> str:
    return f"set ({len(v)} chars)" if v else "MISSING"


def main() -> int:
    s = load_source_settings()
    ok = True
    print("== Settings (config.ini -> config.local.ini -> environment) ==")
    print(f"  InfluxDB url     : {s.influx_url or 'MISSING'}")
    print(f"  InfluxDB org     : {s.influx_org or '(none)'}   bucket: {s.influx_bucket}")
    print(f"  InfluxDB token   : {mask(s.influx_token)}")
    print(f"  ScyllaDB hosts   : {', '.join(s.scylla_hosts) or 'MISSING'}   port: {s.scylla_port}   keyspace: {s.scylla_keyspace}")
    print(f"  ScyllaDB user    : {s.scylla_username or '(none)'}   password: {mask(s.scylla_password)}   tls: {s.scylla_tls}")

    print("\n== ScyllaDB (metadata) ==")
    meta = ScyllaMetadata(s)
    point = None
    try:
        meta.ping()
        sites = meta.list_sites()
        print(f"  OK  connected, {len(sites)} site(s) in {s.scylla_keyspace}.{s.sites_table}")
        for site in sites[:5]:
            pts = meta.list_points(site["site_id"])
            print(f"      {site['site_id']:<30} {site.get('timezone') or '?':<20} {len(pts)} point(s)")
            point = point or (pts[0] if pts else None)
    except SourceError as exc:
        ok = False
        print(f"  FAIL {exc}")
    finally:
        meta.close()

    print("\n== InfluxDB (readings) ==")
    rd = InfluxReadings(s)
    try:
        rd.ping()
        print("  OK  reachable")
        if point:
            stop = datetime.now(timezone.utc)
            df = rd.read(point, stop - timedelta(days=7), stop)
            print(f"  OK  {point['point_id']}: {len(df)} reading(s) in the last 7 days"
                  + (f", last {df['time'].iloc[-1]}" if len(df) else " (none - check the point_id tag and field)"))
    except SourceError as exc:
        ok = False
        print(f"  FAIL {exc}")
    finally:
        rd.close()

    print("\nAll checks passed." if ok else "\nSome checks failed - see above.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
