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

### D7. Incremental extract must re-read recent history (proposal, to be finalized in Phase 3)
**Decision:** The daily extract will not just fetch "yesterday". It will re-pull a lookback window,
for example the last 7 days by `created_date`, or every row changed since the last run using Socrata's `:updated_at`.
Silver then MERGEs on `unique_key` so the newest version of each request wins.
**Why:** The source runs about a day behind (finding 311-7), and 23% of the rows in the window were changed in the
last 8 days, some created more than six weeks earlier (311-8). Fetching each day only once would leave
statuses and closed dates stale forever. The same lookback applies to weather, whose recent days may be revised (W-5).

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
