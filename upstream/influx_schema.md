# InfluxDB layout read by the Extreme & Change Analytics Lab

InfluxDB has no `CREATE TABLE`. Its "schema" is the measurement, its tags and
its fields. This layout matches the Jensen Beach export
(`La-Z-Boy_Jensen_Beach_AHU1_temperature_42k.xlsx`) and the metadata in
`scylla_schema.cql`.

| Part          | Name             | Type          | Example                          | From the export column |
|---------------|------------------|---------------|----------------------------------|------------------------|
| bucket        | `building_data`  | –             | (1.x: database + retention)      | –                      |
| measurement   | `sensor_reading` | –             |                                  | –                      |
| tag           | `site_id`        | string        | `la-z-boy-jensen-beach`            | (site)                 |
| tag           | `point_id`       | string        | `la-z-boy-jensen-beach.ahu1.ch0`   | (point) = ScyllaDB `points.point_id` |
| tag           | `day_night`      | string        | `Day` / `Night`                  | Day/Night              |
| field         | `value`          | float         | `73.2236`                        | AHU 1 (channel 0)      |
| timestamp     | `_time`          | UTC, seconds  | `1754062167`                     | Timestamp (UTC)        |

Not stored in InfluxDB (comes from ScyllaDB or is derived):
`Date`, `Time` (local time from `_time` + `sites.timezone`), `Timezone`
(`sites.timezone`), units (`points.units`), value column name (`points.point_name`).

`day_night` is stored per reading because in the export it follows the
seasons (day starts between about 06:30 and 08:00), so it cannot be rebuilt
from a fixed clock time. It is a tag (only two values, cheap to filter).

## Example in line protocol

```
sensor_reading,site_id=la-z-boy-jensen-beach,point_id=la-z-boy-jensen-beach.ahu1.ch0,day_night=Day value=73.2236 1754062167
sensor_reading,site_id=la-z-boy-jensen-beach,point_id=la-z-boy-jensen-beach.ahu1.ch0,day_night=Day value=73.2236 1754063070
```

(write with precision = seconds)

## The query the app runs (InfluxDB 2.x / Cloud, Flux)

```flux
from(bucket: "building_data")
  |> range(start: 2025-08-01T00:00:00Z, stop: 2025-09-01T00:00:00Z)
  |> filter(fn: (r) => r._measurement == "sensor_reading")
  |> filter(fn: (r) => r.point_id == "la-z-boy-jensen-beach.ahu1.ch0")
  |> filter(fn: (r) => r._field == "value")
  |> keep(columns: ["_time", "_value", "day_night"])
  |> sort(columns: ["_time"])
```

Raw readings are read (no `aggregateWindow`), so the analysis sees exactly
what the sensor recorded - the same as the export file. Long ranges are read
in chunks of 31 days.

## Schema check queries (for the InfluxDB team)

```flux
import "influxdata/influxdb/schema"
schema.measurements(bucket: "building_data")
schema.measurementTagKeys(bucket: "building_data", measurement: "sensor_reading")
schema.measurementFieldKeys(bucket: "building_data", measurement: "sensor_reading")
```

InfluxDB 1.x: `SHOW MEASUREMENTS`, `SHOW TAG KEYS FROM sensor_reading`, `SHOW FIELD KEYS FROM sensor_reading`.

## Access the app needs

A **read-only token** for the bucket `building_data` (InfluxDB 2.x: an API token
with read permission on that bucket only).
