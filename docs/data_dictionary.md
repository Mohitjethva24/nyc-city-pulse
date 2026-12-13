# Data dictionary

The raw source fields and what we plan to do with each one. **Raw type** is the type in the API's JSON.
**Silver type** is the type we will cast to. **Fill %** comes from the full-day sample (2026-12-01, 12,488 rows);
see [data_profile.md](data_profile.md).

Planned action:
- **keep**: carried into Silver
- **keep (clean)**: carried in with a cleaning rule
- **drop**: not needed, or redundant with another column

This file describes the *sources*. Silver and Gold table definitions are added in Phases 5 and 6.

---

## 1. NYC 311 service requests (`erm2-nwe9`)

Grain: **one row per service request**. Primary key: `unique_key`. Records are updated in place after creation
(status, closed date, resolution), so the same key can arrive many times with newer values.

### Identity and time

| Column | Raw type | Silver type | Fill % | Description | Action |
|---|---|---|---|---|---|
| `unique_key` | string | STRING | 100 | Unique id of the request, e.g. `71303255`. Kept as text: it's an id, not a number to do maths on | keep, primary key |
| `created_date` | string | TIMESTAMP | 100 | When the request was opened, NY local time, no timezone in the value | keep, partition/join date |
| `closed_date` | string | TIMESTAMP | 79.4 | When the request was closed. Missing while open. 2.9% are date-only (00:00:00) | keep (clean): flag if before `created_date` |
| `due_date` | string | TIMESTAMP | 0.4 | Agency target date, rarely filled | drop |
| `resolution_action_updated_date` | string | TIMESTAMP | 83.6 | Last time the resolution text changed | keep |

### What and who

| Column | Raw type | Silver type | Fill % | Description | Action |
|---|---|---|---|---|---|
| `agency` | string | STRING | 100 | Agency code, e.g. `NYPD`, `HPD`. 14 values in the window | keep, use for `dim_agency` |
| `agency_name` | string | — | 100 | Agency full name. A known source issue, though it was consistent with `agency` in our sample | drop, use our own mapping |
| `complaint_type` | string | STRING | 100 | Main category, e.g. `Illegal Parking`. 195 raw / 182 distinct after case normalization | keep (clean): trim + title-case; keep raw copy |
| `descriptor` | string | STRING | 100 | Sub-category, e.g. `Posted Parking Sign Violation` | keep |
| `descriptor_2` | string | STRING | 57.8 | Extra detail (mostly HPD), e.g. `No Heat`. Contains literal `N/A` | keep (clean): `N/A` → null |
| `status` | string | STRING | 100 | Closed / In Progress / Open / Assigned / Pending / Unspecified | keep (clean): `Unspecified` → null |
| `resolution_description` | string | STRING | 83.5 | Free text of what the agency did (up to ~900 chars) | keep |
| `open_data_channel_type` | string | STRING | 100 | How it was reported: ONLINE / MOBILE / PHONE / OTHER / UNKNOWN | keep |

### Location

| Column | Raw type | Silver type | Fill % | Description | Action |
|---|---|---|---|---|---|
| `borough` | string | STRING | 100 | BRONX, BROOKLYN, MANHATTAN, QUEENS, STATEN ISLAND, or `Unspecified` (0.1%) | keep (clean): `Unspecified` → Unknown member |
| `incident_zip` | string | STRING | 99.2 | 5-digit ZIP. Text, so leading zeros are never lost | keep |
| `incident_address` | string | STRING | 97.5 | Street address | keep |
| `street_name` | string | STRING | 97.5 | Street part of the address | keep |
| `cross_street_1` / `cross_street_2` | string | STRING | 93.7 | Nearest cross streets | keep |
| `intersection_street_1` / `_2` | string | — | 93.5 | Same as the cross streets in 95% of rows | drop |
| `address_type` | string | STRING | 99.4 | ADDRESS / INTERSECTION / BLOCKFACE / ... | keep |
| `city` | string | — | 94.8 | Mail city or neighborhood (ASTORIA, JAMAICA), not a borough | drop |
| `landmark` | string | — | 87.2 | Equal to `street_name` on 10,488 of 10,884 filled sample rows (96%) | drop |
| `location_type` | string | STRING | 92.6 | e.g. Street/Sidewalk, Apartment, Building-Wide | keep |
| `latitude` | string | DOUBLE | 98.4 | WGS84 latitude. All values inside NYC | keep |
| `longitude` | string | DOUBLE | 98.4 | WGS84 longitude | keep |
| `location` | object | — | 98.4 | GeoJSON point repeating lat/lon | drop |
| `x_coordinate_state_plane` / `y_...` | string | — | 98.5 | NY State Plane coordinates (feet) | drop |
| `community_board` | string | STRING | 100 | e.g. `12 MANHATTAN`. 166 sample rows are `Unspecified <BOROUGH>` or `0 Unspecified` | keep (clean): placeholders → null |
| `council_district` | string | INT | 98.0 | City Council district number | keep |
| `police_precinct` | string | STRING | 100 | e.g. `Precinct 114` | keep |
| `bbl` | string | STRING | 90.2 | Borough-Block-Lot tax lot id (10 digits) | keep |
| `park_borough` | string | — | 100 | Identical to `borough` in the sample | drop |
| `park_facility_name` | string | — | 100 | Almost always `Unspecified` / `N/A` | drop |

### Rarely used (sparse, specific complaint types)

| Column | Fill % | Description | Action |
|---|---|---|---|
| `vehicle_type` | 4.0 | Vehicle type for vehicle complaints | keep |
| `facility_type` | 3.4 | e.g. `DSNY Garage`, mostly `N/A` | drop |
| `bridge_highway_name` / `_direction` / `_segment` | <1 | Bridge/highway/subway details | drop |
| `road_ramp` | 0.2 | Roadway / Ramp | drop |
| `taxi_company_borough`, `taxi_pick_up_location` | ~1 | Taxi complaint details | drop |

### Metadata we add in Bronze (Phase 4)

| Column | Type | Description |
|---|---|---|
| `_source_file` | STRING | Volume path of the JSON file the row came from |
| `_ingested_at` | TIMESTAMP | When Auto Loader loaded the row |
| `_rescued_data` | STRING | JSON of any field that didn't fit the inferred schema |

---

## 2. Open-Meteo daily weather (archive API)

Grain: **one row per calendar day** (America/New_York) for a single point in New York City.
Primary key: `time` (date). The API returns columns as parallel arrays under `daily`; we turn them into rows.

| Field | Raw type | Silver type | Unit | Description | Action |
|---|---|---|---|---|---|
| `daily.time` | string (`YYYY-MM-DD`) | DATE | — | Local date, join key to `dim_date` | keep, primary key |
| `daily.temperature_2m_max` | number | DOUBLE | °C | Max air temperature at 2 m | keep |
| `daily.temperature_2m_min` | number | DOUBLE | °C | Min air temperature at 2 m | keep |
| `daily.temperature_2m_mean` | number | DOUBLE | °C | Mean air temperature at 2 m | keep |
| `daily.precipitation_sum` | number | DOUBLE | mm | Total precipitation (rain + snow water equivalent) | keep |
| `daily.rain_sum` | number | DOUBLE | mm | Rain only | keep |
| `daily.snowfall_sum` | number | DOUBLE | cm | Snowfall depth | keep |
| `daily.wind_speed_10m_max` | number | DOUBLE | km/h | Max wind speed at 10 m | keep |
| `latitude`, `longitude` | number | — | degrees | Grid cell actually used (40.738, -74.043) | drop (constant) |
| `elevation` | number | — | m | Grid cell elevation (27 m) | drop (constant) |
| `timezone`, `utc_offset_seconds`, `daily_units`, `generationtime_ms` | various | — | — | Response metadata | drop (units documented here) |

Weather data by [Open-Meteo.com](https://open-meteo.com/), licensed under CC BY 4.0.
