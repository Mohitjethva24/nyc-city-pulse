# Design decisions

A running log of the choices made in this project and why. Newest entries go at the bottom of each phase.

---

## Phase 1: Setup

### D1. Medallion architecture (Bronze, Silver, Gold)
**Decision:** Split the pipeline into three layers, each in its own schema.
**Why:** The 311 data is messy (missing boroughs, bad dates, duplicates). Keeping an untouched raw copy in Bronze
means any cleaning mistake in Silver can be fixed and replayed without calling the API again. Gold is shaped
purely for reporting, so the dashboard never has to deal with dirty data.

### D2. API calls run locally / in GitHub Actions, not in Databricks
**Decision:** The extract scripts run on my laptop (backfill) and in GitHub Actions (daily), then upload files to a Volume.
**Why:** Databricks Free Edition restricts outbound internet access, so notebooks cannot reliably reach the APIs.
This also separates "getting data" from "processing data", which is a common real-world pattern (a landing zone).

### D3. A managed Volume as the landing zone
**Decision:** Raw JSON files land in `city_pulse.bronze.landing`, a managed Unity Catalog Volume.
**Why:** Volumes are governed by Unity Catalog like tables, so permissions and lineage work the same way.
A managed Volume needs no cloud storage credentials, which keeps the setup simple on Free Edition.
It lives in the `bronze` schema because it holds the rawest form of the data.

### D4. A separate `audit` schema
**Decision:** Data quality results go to `city_pulse.audit`, not into silver or gold.
**Why:** Pipeline metadata is not business data. Keeping it separate stops the dashboard schemas from filling up
with operational tables and makes it easy to give different people access to each.

### D5. Idempotent setup script
**Decision:** Every statement in `00_setup_catalog.sql` uses `IF NOT EXISTS`.
**Why:** The script can be run again at any time (new workspace, a teammate's setup, CI) without errors or side effects.

---

## Phase 2: Explore and profile

### D6. Profile before building
**Decision:** Measure the raw sources with a repeatable script (`extract/profile_sources.py`) and write the results
down (`docs/data_profile.md`) before writing any pipeline code.
**Why:** Every Silver rule should come from a measured problem, not a guess. The profile turned up problems
I would have missed otherwise: complaint types changing case mid-window, and old records being updated for weeks.

### D7. Incremental extract must re-read recent history (finalized in Phase 3)
**Decision:** The daily extract will not just fetch "yesterday". It will re-pull a lookback window,
for example the last 7 days by `created_date`, or every row changed since the last run using Socrata's `:updated_at`.
Silver then MERGEs on `unique_key` so the newest version of each request wins.
**Why:** The source runs about a day behind (finding 311-7), and 23% of the rows in the window were changed in the
last 8 days, some created more than six weeks earlier (311-8). Fetching each day only once would leave
statuses and closed dates stale forever. The same lookback applies to weather, whose recent days may be revised (W-5).

**Final (Phase 3):** Re-pull the last **7 days by `created_date`** on every run (`--lookback-days`, default 7),
and also fill any gap since the last watermark. I chose `created_date` over `:updated_at` because it keeps the simple
"one file per created day" layout and matches how the API is documented and partitioned. The known trade-off is that
changes to requests older than 7 days are missed. The fix is an occasional deeper refresh
(`fetch_311.py --start <date 30+ days back>`), which the same code supports.

### D8. Normalize complaint_type, keep the raw value
**Decision:** In Silver, `complaint_type` is trimmed and title-cased. The original goes into `complaint_type_raw`.
**Why:** HPD switched from UPPERCASE to Title Case (311-1), which split 13 types in two. Without normalizing,
"Heat/Hot Water" is undercounted by about 75%. Keeping the raw value lets us audit the mapping.

### D9. Treat placeholders as missing
**Decision:** `Unspecified`, `N/A` and `0 Unspecified` become null in Silver. In Gold they map to an explicit
"Unknown" dimension member.
**Why:** Otherwise "Unspecified" shows up as a sixth borough on the dashboard. An explicit Unknown member keeps the
rows in the totals and makes the gap visible.

### D10. Medians, not averages, for response time
**Decision:** Gold response-time metrics use median and p90 hours, only for rows that are Closed with
`closed_date >= created_date`, and always show the open count alongside.
**Why:** Resolution time is very skewed (median 5.4 h, p99 230 h) and right-censored (slow requests aren't closed
yet). An average would be pulled around by a few extreme cases and would look better than reality.

---

## Phase 3: Extract

### D11. Every run writes new file names; nothing is overwritten
**Decision:** Files are named `<source>_<day>_<run_id>.json.gz`, where `run_id` is the UTC start time of the run, and
uploads use `overwrite=False`.
**Why:** The lookback re-pulls days we already have. If we overwrote `2026-12-01.json`, Auto Loader would not see the
change (by default it only picks up *new* file paths), and we would lose the earlier version. With new names, Bronze
stays append-only with full history, and Silver picks the newest version of each `unique_key`.

### D12. Gzipped JSON Lines, raw content unchanged
**Decision:** One JSON object per line, gzip-compressed. 311 rows are stored exactly as the API returned them.
Weather keeps the API's response shape (arrays of length 1 per day).
**Why:** Spark reads JSON Lines in parallel without the slow `multiLine` mode, and reads `.gz` files natively.
Compression cuts upload size about 10x. Leaving the content untouched keeps Bronze a faithful copy of the source.

### D13. state.json as the watermark
**Decision:** `state.json` stores, per source, `last_extracted_date` (moved forward only after a fully successful run,
never backwards) and the list of files already uploaded.
**Why:** A crashed run restarts from the old watermark, so no day is skipped. The upload list makes re-running the upload
safe. Each script re-reads the state right before saving, so one script never wipes another's progress. That's
enough because the pipeline runs the scripts one after another, but it isn't a lock for truly parallel runs.
**Open point for Phase 7:** GitHub Actions runners start empty every time, so the state must be kept between runs
(for example, stored in the Volume).

### D14. Days with no rows produce no file
**Decision:** If the API returns 0 rows for a day, we log a warning and write nothing.
**Why:** It almost always means the source hasn't published that day yet. An empty file would add noise to Bronze,
and the next run's lookback picks the day up anyway.

---

## Final: simplified to a beginner-level scope

### D15. Smaller dataset and plain SQL instead of the full plan
**Decision:**
- **Data:** 9 days of 311 data (2026-09-14 to 09-22) instead of 3 months.
- **Transformations:** Bronze, Silver and Gold are plain SQL `CREATE OR REPLACE TABLE` statements, run by `run_pipeline.py`.
- **Dropped:** Auto Loader, MERGE, the star schema, the bundle/Job, GitHub Actions and the dashboard.
**Why:** The 311 API takes about 40 seconds per day without an app token, so 90 days would take an hour. The goal
became a complete, understandable pipeline. Rebuilding the tables in full is simple and correct at this size
(about 100k rows). Dedupe and quarantine are still done, with `QUALIFY ROW_NUMBER()` and a rejected table.
The extract code still supports longer backfills and incremental runs, so the project can grow later.

### D16. Gold = one table per business question
**Decision:** Three Gold tables (`top_complaints_by_borough`, `agency_response_times`, `daily_complaints_weather`)
instead of dimensions and a fact table.
**Why:** Each table answers one question directly and is easy to chart. A star schema is the better design once
there are many questions over the same data.
