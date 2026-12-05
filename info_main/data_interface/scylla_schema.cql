-- scylla_schema.cql - metadata tables in ScyllaDB read by the Extreme & Change Analytics Lab.
--
-- Built from the Jensen Beach export (La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx):
--   Date | Time | Timezone | Timestamp (UTC) | Day/Night | AHU 1 (channel 0)
--   units row: MM/DD/YYYY | hh:mm:ss | | seconds | | Fahrenheit
--
-- ScyllaDB holds what DESCRIBES a sensor point (site, time zone, equipment,
-- point name, units, where its readings are in InfluxDB). The readings
-- themselves are in InfluxDB (see influx_schema.md).
--
-- The app only READS these tables (SELECT). It needs a role with SELECT on the
-- keyspace and nothing else. Run this file only on a development / test cluster.

CREATE KEYSPACE IF NOT EXISTS titanium_meta
  WITH replication = {'class': 'NetworkTopologyStrategy', 'replication_factor': 3}
  AND durable_writes = true;
-- single-node dev cluster: {'class': 'SimpleStrategy', 'replication_factor': 1}

USE titanium_meta;

-- One row per site (building). Time zone drives the Date / Time / Timezone columns.
CREATE TABLE IF NOT EXISTS sites (
    site_id      text PRIMARY KEY,      -- 'la-z-boy-jensen-beach'
    site_name    text,                  -- 'La-Z-Boy Jensen Beach'
    customer     text,                  -- 'La-Z-Boy'
    city         text,                  -- 'Jensen Beach, FL'
    timezone     text,                  -- IANA name: 'America/New_York'
    latitude     double,
    longitude    double,
    active       boolean,
    updated_at   timestamp
);

-- One row per sensor point. Partitioned by site, so "all points of a site"
-- is a single-partition read (the app's dropdown).
CREATE TABLE IF NOT EXISTS points (
    site_id             text,           -- -> sites.site_id
    point_id            text,           -- 'la-z-boy-jensen-beach.ahu1.ch0' = InfluxDB tag point_id
    equipment           text,           -- 'AHU 1'
    channel             int,            -- 0
    point_name          text,           -- 'AHU 1 (channel 0)' = value column name in the export
    quantity            text,           -- 'temperature'
    units               text,           -- 'Fahrenheit' (units row in the export)
    influx_bucket       text,           -- 'building_data'
    influx_measurement  text,           -- 'sensor_reading'
    influx_field        text,           -- 'value'
    interval_seconds    int,            -- 900 (nominal reading interval)
    active              boolean,
    updated_at          timestamp,
    PRIMARY KEY ((site_id), point_id)
) WITH CLUSTERING ORDER BY (point_id ASC);

-- Example rows (the Jensen Beach file)
INSERT INTO sites (site_id, site_name, customer, city, timezone, latitude, longitude, active, updated_at)
VALUES ('la-z-boy-jensen-beach', 'La-Z-Boy Jensen Beach', 'La-Z-Boy', 'Jensen Beach, FL',
        'America/New_York', 27.2545, -80.2298, true, toTimestamp(now()));

INSERT INTO points (site_id, point_id, equipment, channel, point_name, quantity, units,
                    influx_bucket, influx_measurement, influx_field, interval_seconds, active, updated_at)
VALUES ('la-z-boy-jensen-beach', 'la-z-boy-jensen-beach.ahu1.ch0', 'AHU 1', 0, 'AHU 1 (channel 0)',
        'temperature', 'Fahrenheit', 'building_data', 'sensor_reading', 'value', 900, true, toTimestamp(now()));

-- Read-only role for the app (run as a superuser)
-- CREATE ROLE IF NOT EXISTS analytics_ro WITH PASSWORD = '<choose>' AND LOGIN = true;
-- GRANT SELECT ON KEYSPACE titanium_meta TO analytics_ro;

-- The two queries the app runs
-- SELECT site_id, site_name, timezone, city FROM sites;
-- SELECT * FROM points WHERE site_id = ?;
