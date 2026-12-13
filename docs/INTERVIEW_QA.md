# Interview Q&A

Questions an interviewer could ask about this project, with answers in my own words.

---

## Phase 1: Setup

**Q: What is the medallion architecture and why did you use it?**
A: It splits a pipeline into Bronze (raw), Silver (clean) and Gold (business-ready) layers. I used it because the
311 data is messy. Keeping the raw data untouched in Bronze means I can fix a cleaning bug and rebuild Silver and Gold
without calling the API again. Each layer has a clear job, which makes problems easier to trace.

**Q: What is Unity Catalog?**
A: It is the governance layer in Databricks. It gives every table and volume a three-level name
(`catalog.schema.object`), controls who can access what with SQL GRANTs, and tracks lineage between tables.
In this project the catalog is `city_pulse` with schemas `bronze`, `silver`, `gold` and `audit`.

**Q: What is a Volume and why not just write files to DBFS?**
A: A Volume is file storage governed by Unity Catalog. Unlike the old DBFS root, it has permissions and lineage
like a table. Databricks now recommends Volumes over DBFS for raw files. My raw JSON lands in
`/Volumes/city_pulse/bronze/landing` and Auto Loader reads it from there.

**Q: Managed vs external volume?**
A: For a managed volume Databricks chooses and manages the storage location, and dropping it deletes the files.
An external volume points to cloud storage you control and needs a storage credential. I chose managed
because it needs no cloud setup and is supported on Free Edition.

**Q: Why do the API calls run outside Databricks?**
A: Free Edition restricts outbound internet access. So I extract locally and in GitHub Actions and upload the files
to a Volume. That also gives a clean landing-zone boundary between ingestion and processing, which is common in
real pipelines where a separate tool (Fivetran, ADF, Airbyte) drops files for the lakehouse.

**Q: How do you handle secrets?**
A: Locally in a gitignored `.env` file loaded with `python-dotenv`; in CI as GitHub repository secrets.
The repo only contains `.env.example` with empty values. Nothing is printed to logs.

**Q: What does idempotent mean, and where did you apply it?**
A: Running something twice gives the same result as running it once. My setup script uses `IF NOT EXISTS` on
every statement so it can be rerun safely. Later phases use the same idea with Auto Loader checkpoints and MERGE.

---

## Phase 2: Explore and profile

**Q: How did you get to know the data before building the pipeline?**
A: I wrote a profiling script that runs aggregations on the Socrata server for three months (about 990k rows)
and downloads one full day for column-level checks. I recorded volumes, fill rates, distributions and rule
violations in a data profile document, and every Silver rule points back to one of those findings.

**Q: What was the most surprising thing you found?**
A: The source data keeps changing. Using Socrata's `:updated_at` field, I found 23% of three months of requests
were modified in a single week, some six weeks after creation. So the extract re-reads a lookback window, and
Silver upserts by `unique_key` with MERGE instead of appending.

**Q: Give an example of a data quality issue and how you handle it.**
A: HPD switched complaint types from UPPERCASE to Title Case in the middle of my window, so "HEAT/HOT WATER" and
"Heat/Hot Water" counted as different categories, undercounting heat complaints by about 75%. In Silver I trim and
title-case the value and keep the raw one for auditing. Another: 943 requests were closed before they were created.
Those go to a quarantine table with a reject reason instead of being deleted.

**Q: How do you measure agency response time fairly?**
A: Median and p90 hours, not the mean, because the distribution is very skewed (median 5 h, p99 230 h). I only use
rows that are Closed with a closed date after the created date, and I show the open count next to it. Recent
requests are right-censored, since only the quick ones are closed so far, so the median looks too good if you hide that.

**Q: How do you join 311 data with weather?**
A: On the local calendar date in New York. I request the weather with `timezone=America/New_York` so its days
line up with `created_date`, which is also NY local time. It's a many-to-one join through a date dimension.
One limitation: the weather is a single point for the whole city, so I analyse it city-wide by day.

**Q: What's the difference between a null and a placeholder, and why does it matter?**
A: A null means no value. A placeholder is a string like "Unspecified" or "N/A" that means the same thing but
looks like a real category. Left alone, "Unspecified" becomes a sixth borough on a chart. I turn placeholders
into nulls in Silver and map them to an explicit "Unknown" member in Gold.

---

## Phase 3: Extract

**Q: How does your incremental load work?**
A: A watermark in `state.json` records the last day extracted. Each run starts from the earlier of "the day after
the watermark" and "7 days ago", and ends at yesterday in New York time. The 7-day lookback re-pulls recent days
because 311 records keep changing and the newest day is incomplete. The watermark only moves forward, and only
after the whole run succeeds, so a crash never skips a day.

**Q: What if the job doesn't run for two weeks?**
A: The start date is `min(watermark + 1, yesterday - 6)`, so the next run covers the full gap automatically.
No manual backfill is needed.

**Q: You re-download the same days. How do you avoid duplicates?**
A: I don't avoid them at extraction. Each run writes new, versioned file names, so Bronze keeps every version,
append-only. Silver then dedupes on `unique_key`, keeping the newest version, and MERGEs into the target table.
Duplicates are expected and handled in one well-defined place.

**Q: Why not overwrite the file for a day when you re-pull it?**
A: Auto Loader tracks which file paths it has already processed and ignores changes to existing paths by default.
An overwritten file would never reach Bronze. New names also keep history, which helps with debugging.

**Q: Why gzipped JSON Lines?**
A: JSON Lines (one record per line) lets Spark split and read files in parallel. A single big JSON array needs
multiLine mode, which is slower. Gzip cuts upload size about 10x, and Spark decompresses `.gz` automatically.

**Q: How do you handle API failures?**
A: Retries with exponential backoff on throttling (429), server errors (5xx) and network errors. Other 4xx errors
fail immediately because they're bugs in my request. Pagination is ordered by `unique_key` so pages are stable.

**Q: What's the weakness of your incremental design?**
A: Changes to requests older than the 7-day lookback are missed. I measured that in profiling (about 12k rows from
six weeks earlier changed in one week). The mitigation is an occasional deeper refresh with a longer window. A fully
change-based alternative would query Socrata's `:updated_at` field. I chose `created_date` to keep one file per day
and a simple design.

---

## Bronze, Silver, Gold and data quality

**Q: Walk me through your pipeline.**
A: Python scripts pull 311 requests and weather from two APIs, write one gzipped JSON Lines file per day, and upload
them to a Unity Catalog Volume. Bronze loads the files as-is with `read_files`, plus the source file name. Silver
casts types, normalizes complaint types, labels unknown boroughs, dedupes on `unique_key` and moves impossible rows
to a rejected table. Gold has one table per business question. Finally, 8 data quality checks write PASS/FAIL to
`audit.dq_results`.

**Q: How do you dedupe?**
A: `QUALIFY ROW_NUMBER() OVER (PARTITION BY unique_key ORDER BY _source_file DESC) = 1`. File names contain the
extraction time, so the newest version of each request wins.

**Q: Why rebuild the tables in full instead of loading incrementally?**
A: At about 100k rows a full rebuild takes seconds, is always correct and is idempotent. For bigger data I would
switch Bronze to Auto Loader (only new files) and Silver to MERGE (only changed keys).

**Q: What did the data show?**
A: Illegal Parking is the top complaint in every borough. NYPD closes requests fastest (median 1.6 hours), while
HPD (172 h) and Parks (257 h) are much slower. Rainy days had a bit fewer requests than dry days, but 9 days is too
few to draw a conclusion. I'd say that openly rather than overclaim.

**Q: What would you add next?**
A: A longer backfill with an app token, Auto Loader + MERGE, a scheduled job, a dashboard on the Gold tables, and pytest.
