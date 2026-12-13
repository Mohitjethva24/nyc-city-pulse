# Data profile

What the raw data actually looks like, measured before building the pipeline. Every number here comes from
`extract/profile_sources.py` (plus a few follow-up queries noted inline), run on **2026-12-13**.

To reproduce:

```powershell
python extract/profile_sources.py --start 2026-09-14 --end 2026-12-12 --sample-day 2026-12-01
```

Results land in `data/profile/` (gitignored). The numbers will drift slightly on a rerun because the 311 source
keeps updating old records (see finding 311-8).

**Profile window:** 2026-09-14 to 2026-12-12 (90 days), the same ~3 months we will backfill in Phase 3.

---

## 1. NYC 311 service requests

### 1.1 Volume

| Metric | Value |
|---|---|
| Rows in window | **992,594** |
| Distinct `unique_key` | 992,594 (no duplicates inside one query) |
| Columns seen in the raw JSON | 44 |
| Typical weekday | 11,000 to 13,500 rows |
| Typical weekend day | 8,000 to 10,500 rows |
| Last day in window (2026-12-12) | **702 rows**, incomplete (see 311-7) |
| Full-day sample (2026-12-01) | 12,488 rows, about 20 MB of indented JSON |

### 1.2 Business dimensions

**Borough** (`borough`)

| Borough | Rows | Share |
|---|---|---|
| BROOKLYN | 319,657 | 32.2% |
| QUEENS | 231,306 | 23.3% |
| MANHATTAN | 212,057 | 21.4% |
| BRONX | 192,835 | 19.4% |
| STATEN ISLAND | 35,584 | 3.6% |
| Unspecified | 1,155 | 0.1% |

**Agency** (`agency`): 14 agencies. NYPD 428,479 (43.2%), HPD 250,446 (25.2%), DSNY 75,420, DOT 63,374,
DEP 51,227, DPR 31,731, DOB 28,982, DHS 22,336, DOHMH 21,958, TLC 10,038, DCWP 5,903, EDC 1,396, OOS 1,224, OTI 80.

**Status**: Closed 871,363 (87.8%), In Progress 69,933, Open 47,240, Assigned 3,593, Pending 404, Unspecified 61.

**Channel** (`open_data_channel_type`): ONLINE 55.6%, MOBILE 18.6%, PHONE 18.2%, UNKNOWN 7.2%, OTHER 0.3%.

**Complaint type**: 195 distinct raw values, **182 after lower-casing** (see 311-1). Top 10 raw values:
Illegal Parking 169,008 · Noise - Residential 94,506 · HEAT/HOT WATER 68,410 · Blocked Driveway 49,589 ·
Noise - Street/Sidewalk 38,196 · UNSANITARY CONDITION 32,527 · Heat/Hot Water 22,249 · Street Condition 20,527 ·
Noise 19,585 · Abandoned Vehicle 19,092.

### 1.3 Completeness (whole window)

| Check | Rows | % of window |
|---|---|---|
| `closed_date` is null | 108,882 | 11.0% (mostly still-open requests, expected) |
| `borough` = 'Unspecified' | 1,155 | 0.12% |
| `borough` is null | 0 | 0% |
| `incident_zip` is null | 9,273 | 0.93% |
| `latitude` is null | 15,394 | 1.55% |
| `resolution_action_updated_date` is null | 49,758 | 5.0% |
| `complaint_type` / `agency` is null | 0 | 0% |

Column fill rates from the full-day sample (2026-12-01, 12,488 rows) are in the
[data dictionary](data_dictionary.md). Sparse columns: `bridge_highway_*` (<1%), `road_ramp` (0.2%),
`taxi_*` (~1%), `due_date` (0.4%), `facility_type` (3.4%), `vehicle_type` (4.0%).

### 1.4 Findings that drive the Silver rules

**311-1. Complaint types change case partway through the window.**
HPD logged `HEAT/HOT WATER`, `PLUMBING`, `UNSANITARY CONDITION` and 10 other types in UPPERCASE until
**2026-11-30**, and in Title Case (`Heat/Hot Water`, ...) both before and after. 13 types have two spellings.
Counted raw, "Heat/Hot Water" looks like two separate complaints, and its total is understated by about 75%.
→ *Silver:* normalize `complaint_type` (trim, then title-case) before grouping. Keep the raw value too.

**311-2. Every value arrives as a string.**
Numbers (`latitude`, `incident_zip`, `council_district`, `bbl`) and timestamps (`created_date`, `closed_date`)
are JSON strings. Timestamps look like `2026-12-01T09:50:43.000`, with **no timezone**. They are New York local time.
→ *Silver:* cast explicitly. Treat timestamps as America/New_York.

**311-3. Null fields are missing from the JSON, not sent as null.**
Socrata drops a key from a row when its value is empty. So the set of keys differs from row to row: a
row with no `closed_date` has no `closed_date` key at all.
→ *Bronze:* don't rely on the first file's schema. Let Auto Loader infer and evolve the schema, and keep
`_rescued_data` to catch anything unexpected.

**311-4. Closed before created.**
943 rows (0.11% of closed rows) have `closed_date < created_date`. In the sample, all 4 such rows were DEP.
→ *Silver:* quarantine with `reject_reason = 'closed_before_created'`.

**311-5. Status and closed_date disagree.**
- 12,357 rows have a `closed_date` but a status that isn't Closed. In the sample: Open 200,
  In Progress 24, Assigned 12. This looks like a closed date set in advance or a status reopened later.
- 8 rows have status Closed but no `closed_date`.
→ *Silver:* keep these rows but flag them. Resolution-time metrics only use rows where status = Closed
*and* `closed_date >= created_date`.

**311-6. Suspicious timestamps.**
- 12,488 rows (1.3%) were closed in the same second they were created, which suggests automatic closures.
  We keep them, but they pull the median response time down.
- 25,815 closed rows (2.9%) have `closed_date` at exactly 00:00:00, which means a date without a time.
  In the sample, 138 of 166 were DOB. Response times for those agencies are only accurate to the day.
- `created_date` at exactly midnight is rare (23 rows), so creation times can be trusted.

**311-7. The source runs about one day behind, and the latest day is incomplete.**
On 2026-12-13 the newest `created_date` was 2026-12-12 01:51, so 2026-12-12 had only 702 rows instead of
about 11,000. → *Extract:* never treat the most recent day as final (see D7 in DECISIONS.md).

**311-8. Old records keep changing.**
Using Socrata's hidden system field `:updated_at`, **230,878 rows (23%) created in the window were changed
in the last 8 days**. 12,438 of them were created more than six weeks ago. Requests get closed, reassigned and
re-resolved long after they are created. → *Extract:* re-pull a lookback window. *Silver:* MERGE on
`unique_key` so updates overwrite older versions (see D7).

**311-9. Placeholder strings instead of nulls.**
`Unspecified` (borough, park_facility_name, status), `N/A` (descriptor_2: 1,567 of 12,488 rows in the sample;
facility_type; road_ramp), and channel `UNKNOWN`. → *Silver:* turn placeholders into null, or into an
explicit "Unknown" member in the Gold dimensions, so they don't show up as fake categories.

**311-10. Redundant columns.**
- `location` is a nested GeoJSON object (`{"type": "Point", "coordinates": [lon, lat]}`) that repeats
  `latitude`/`longitude`.
- `park_borough` matched `borough` on all 12,488 sample rows.
- `intersection_street_1/2` matched `cross_street_1/2` on 11,396 of 11,952 sample rows (95%).
→ *Silver:* drop them.

**311-11. `agency` vs `agency_name`.**
In the sample the two were consistent (13 pairs, one name per code). We still use `agency`: it's a short,
stable code that suits a dimension key. Names are long, free text and known to be unreliable in this dataset.
The full name will come from our own `dim_agency` mapping.

**311-12. `city` is a mail city, not a borough.**
It contains neighborhoods such as ASTORIA, JAMAICA and FLUSHING, and it was null on 644 sample rows.
→ Use `borough` for borough analysis. Ignore `city`.

**311-13. Coordinates look clean.** No latitude/longitude outside a generous NYC bounding box
(lat 40.4–41.0, lon -74.3 to -73.6). Every `incident_zip` in the sample is 5 digits.

**311-14. Resolution time is heavily skewed** (sample day, 9,917 closed rows):
p10 0.35 h · **median 5.4 h** · p90 113 h · p99 230 h · max 258 h.
These figures are *right-censored*: only about 12 days have passed, so slow requests aren't closed yet and
the median is biased low. → *Gold:* report medians and percentiles, not averages, by agency, and always show
the open-request count next to them.

---

## 2. Open-Meteo daily weather

Request: `latitude=40.71, longitude=-74.01, timezone=America/New_York`, 7 daily variables, same 90-day window.

| Metric | Value |
|---|---|
| Days returned | 90 (2026-09-14 to 2026-12-12), one row per day |
| Nulls | **0** in every variable |
| Response shape | Columnar: `daily.time[]` plus one array per variable, same length and order |
| Grid point actually used | 40.738, -74.043 (snapped to the model grid cell, about 3 km from the request), elevation 27 m |

| Variable | Unit | Min | Max | Notes |
|---|---|---|---|---|
| temperature_2m_max | °C | 6.4 | 29.2 | |
| temperature_2m_min | °C | -0.4 | 20.3 | |
| temperature_2m_mean | °C | 3.6 | 24.5 | |
| precipitation_sum | mm | 0.0 | 61.1 | 56 of 90 days dry |
| rain_sum | mm | 0.0 | 61.1 | equal to precipitation in this window |
| snowfall_sum | cm | 0.0 | 0.0 | **no snow at all** in this window |
| wind_speed_10m_max | km/h | 5.6 | 36.1 | |

**W-1. The response is columnar, not row-based.** Each variable is a parallel array, so Bronze/Silver
has to zip the arrays into one row per day (`arrays_zip` + `explode` in Spark).

**W-2. Units are metric and are listed in `daily_units`.** We store them with the data in the data dictionary
and never convert them silently.

**W-3. One point for the whole city.** All five boroughs get the same weather. That's fine for a city-wide daily
analysis, but it's a limitation worth stating in the README.

**W-4. No snow in the window, and 56 dry days.** The weather question has to be framed around rain versus dry days
and temperature for now. Snow effects need a winter backfill.

**W-5. Recent days can change.** The archive mixes final reanalysis data with recent model estimates, so the last
few days may be revised. As a precaution, the daily extract re-pulls the last week of weather too (D7).

---

## 3. Join between the two sources

- Join key: **the local calendar date**. `date(created_date)` in New York time joins to `weather.time`. Both use
  New York days because we request `timezone=America/New_York`.
- Coverage: all 90 days of 311 data have a matching weather row.
- The join is many-to-one: about 11,000 requests per weather day. In Gold it goes through `dim_date`.
