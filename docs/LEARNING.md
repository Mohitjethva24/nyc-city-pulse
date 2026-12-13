# Learning notes

What I learned in each phase, written so I can explain it without looking at the code.

---

## Phase 1: Setup

### Unity Catalog and the three-level namespace
Every table or volume in Unity Catalog has a full name with three parts: `catalog.schema.object`,
for example `city_pulse.silver.service_requests`.
- **Catalog**: the top level, usually one per project, team or environment (dev / prod).
- **Schema** (also called a database): a group of related objects inside a catalog. Here: one per medallion layer.
- **Object**: a table, view, volume or function.

`USE CATALOG city_pulse;` sets a default, so after it I can write `bronze.landing` instead of the full name.
I still use full names everywhere in the setup script. The SQL Statement API (used by the CLI) runs one
statement per call, and a `USE CATALOG` from one call is forgotten by the next, so short names would break.
Unity Catalog also handles permissions (`GRANT SELECT ON SCHEMA gold TO ...`) and tracks lineage between tables.

### Volumes vs tables
- A **table** stores rows and columns (Delta format) and is queried with SQL.
- A **volume** stores files of any type (JSON, CSV, images) and is accessed by path:
  `/Volumes/<catalog>/<schema>/<volume>/...`.
- A **managed** volume lets Databricks pick the storage location. An **external** volume points to
  storage I own (e.g. an S3 bucket) and needs credentials. I used managed because it is simpler and works on Free Edition.

Raw API files land in the volume first. Auto Loader then reads them into the Bronze table.

### The medallion architecture
- **Bronze**: raw data, as received, plus metadata about where and when it was loaded. Append only.
- **Silver**: cleaned, typed, validated, de-duplicated. Bad rows go to quarantine with a reason.
- **Gold**: business-level tables (star schema, aggregates) that the dashboard reads directly.

Each layer only reads from the one before it, so a problem can be traced back and fixed by replaying a layer.

### Keeping secrets out of git
- Real values (workspace URL, token) live in `.env`, which is listed in `.gitignore`.
- `.env.example` is committed with empty values so anyone can see which variables are needed.
- `python-dotenv` loads `.env` into environment variables at runtime; GitHub Actions gets the same
  values from repository secrets. A leaked token in git history stays there even after deleting the file,
  so it is much easier to never commit it in the first place.

### Idempotency
A step is idempotent if running it twice gives the same result as running it once. `CREATE ... IF NOT EXISTS`
makes the setup script idempotent. The same idea will come back later with MERGE in Silver and with
Auto Loader checkpoints in Bronze.

---

## Phase 2: Explore and profile

### Data profiling
Profiling means measuring the data before trusting it: row counts, fill rates (how often a column has a value),
distinct values, min/max, and rule checks such as "closed before created". The output is a list of findings,
and each finding becomes a cleaning or validation rule later. My script profiles in two ways:
- **Server-side aggregation** for the whole 3 months (`count(*)`, `GROUP BY`), so I don't download a million rows.
- **One full-day sample** downloaded locally, for column-level details that SoQL can't easily compute.

### SoQL (Socrata Query Language)
The 311 API accepts SQL-like URL parameters: `$select`, `$where`, `$group`, `$order`, `$limit`, `$offset`.
`date_trunc_ymd(created_date)` cuts a timestamp to its day. Paging with `$limit/$offset` needs a fixed `$order`
(I use `unique_key`); otherwise rows can move between pages and get skipped or repeated. Socrata also
has hidden system fields such as `:updated_at`, the last time a row changed.

### Mutable source data
I expected 311 requests to be "write once", but they're not: 23% of three months of rows changed in a single week.
That breaks the simple "fetch yesterday" approach. Requests have to be re-fetched and upserted (MERGE) by key.
This is the most important design input for Phases 3 and 5.

### Data freshness and late data
The newest record was about a day old, and the last day held only 702 rows instead of about 11,000. A pipeline
should never treat the latest period as complete. Re-reading a lookback window fixes late data and updates in one go.

### Right-censoring
For requests created recently, only the fast ones are closed yet. A median computed today looks better than the
true median will once everything closes. So: use medians/percentiles, and always show how many are still open.

### Columnar vs row-based JSON
311 returns a list of row objects. Open-Meteo returns one array per variable (`time[]`, `rain_sum[]`, ...),
all in the same order. To get rows, the arrays are zipped together by position (`arrays_zip` + `explode` in Spark).

---

## Phase 3: Extract

### Backfill vs incremental
- **Backfill**: load a historical range once (`--start 2026-09-14 --end 2026-12-12`).
- **Incremental**: each daily run loads only what's new. The same script does both. Without `--start` it reads
  the watermark from `state.json` and continues from there.

### Watermark + lookback
A **watermark** is "how far I've got", here `last_extracted_date`. A pure watermark would only fetch new days,
but 311 rows change after creation, so every run also re-reads a **lookback** window (7 days).
The start date is `min(watermark + 1, yesterday - 6)`, so missed runs are caught up automatically too.
The watermark only moves forward, and only after the whole run succeeds.

### Pagination
The API returns at most 50,000 rows per call. We ask for page after page with `$offset` until a page comes back
shorter than `$limit`. `$order=unique_key` keeps the order fixed so pages don't overlap or skip rows.

### Half-open intervals
A day is `created_date >= day AND created_date < next day`. Using `<` on the upper bound (not `<= 23:59:59`) means
every timestamp belongs to exactly one day, with no gaps and no overlaps.

### Retries with exponential backoff
Public APIs sometimes throttle (HTTP 429) or fail (5xx). We retry those, waiting 2, 4, 8, 16 seconds. We don't retry
other 4xx errors, because those mean our request is wrong and retrying won't help.

### Immutable, versioned raw files
Every run writes new file names (with a run id) and never overwrites. Auto Loader only notices *new* paths, so
overwriting a file would hide the update from Bronze. Keeping every version also gives a full audit trail.

### Atomic file writes
`save_state` writes to `state.json.tmp` and then renames it over `state.json`. The rename happens in one step,
so a crash can never leave a half-written state file.

### Timezones
"Yesterday" is computed in America/New_York with `zoneinfo`. GitHub runners use UTC, so for several hours each
evening UTC is already on the next day. On Windows, `zoneinfo` needs the `tzdata` package for timezone data.

---

## Bronze, Silver, Gold in SQL

### `read_files()` (Bronze)
`SELECT * FROM read_files('/Volumes/.../nyc_311/*/*.json.gz', format => 'json')` reads every matching file into
a table. It unzips `.gz` files, infers the columns, and adds `_rescued_data` for values that don't fit.
`_metadata.file_path` is a hidden column holding each row's source file.

### `CREATE OR REPLACE TABLE ... AS SELECT` (CTAS)
This rebuilds a table from a query on every run. Simple and always correct, because it's a full refresh. It also
makes the pipeline idempotent: running it twice gives the same tables.

### Dedupe with `QUALIFY ROW_NUMBER()` (Silver)
`ROW_NUMBER() OVER (PARTITION BY unique_key ORDER BY _source_file DESC)` numbers the copies of each request,
newest file first. `QUALIFY ... = 1` keeps only the newest. `QUALIFY` filters on a window function the way
`WHERE` filters on a normal column.

### Quarantine
Rows that break a rule go to a separate table with a `reject_reason` instead of disappearing. You can count them,
look at them and fix them.

### Window functions in Gold
`RANK() OVER (PARTITION BY borough ORDER BY COUNT(*) DESC)` ranks complaint types inside each borough.
`percentile_approx(x, 0.5)` is the median. `COUNT_IF(condition)` counts rows where a condition is true.

### Data quality checks
Each check counts "bad" rows (0 = PASS) and the results are stored in `audit.dq_results`. Typical checks: not
null, unique keys, valid values, every day has weather, rejected rows under a threshold.
