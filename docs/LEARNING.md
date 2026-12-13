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
