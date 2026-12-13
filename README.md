# NYC City Pulse

A beginner-friendly, end-to-end data engineering project on real, messy public data: NYC 311 service requests
joined with daily weather, built on Databricks (Free Edition) with the **medallion architecture**
(Bronze → Silver → Gold).

## Business questions

1. Which complaint types are most common in each borough?
2. How quickly do city agencies close requests?
3. Does the weather change what New Yorkers complain about?

## Dashboard

A Databricks AI/BI dashboard built on the three Gold tables. Data: 98,454 NYC 311 requests from
14 to 22 September 2026.

### Overview and question 1: what do people complain about in each borough?

![Dashboard overview: KPIs and top complaints by borough](docs/images/dashboard_overview.png)

The top row shows the scale of the data: **98.45K requests** over 9 days, about **10.9K a day**, and
**3 rainy days**. The bar chart shows the top 10 complaint types in each borough, coloured by borough.
**Illegal Parking is the number one complaint in every borough** (Brooklyn 6,615, Queens 4,918).
Residential noise is second in four boroughs, while in Queens it is Blocked Driveway, another
parking problem. A borough filter lets you compare one borough against another.

### Question 2: how fast do agencies close requests?

![Agency response times](docs/images/dashboard_agencies.png)

The chart shows the **median hours to close** a request for each agency, and the table adds request counts,
how many are still open, and the 90th percentile. **NYPD closes half of its requests within 1.6 hours**, while
HPD (housing) takes about 172 hours and Parks about 257 hours. Medians are used instead of averages because a few
very slow requests would distort an average. The "not closed yet" column matters: Parks still had 1,705 open
requests, so its real median will grow as they close.

### Question 3: does rain change complaint volume?

![Requests per day and weather](docs/images/dashboard_weather.png)

Each bar is one day, coloured by weather (blue = rainy, orange = dry). Rainy days averaged about **10.2K requests**
against **11.3K on dry days**. This is a hint, not a conclusion: there are only 9 days of data, and the rainiest day
(20 September) was a Sunday, when complaint volume is lower anyway. More days are needed to separate the
weather effect from the weekday effect.

## Architecture

```
NYC 311 API ─┐
             ├─> Python extract scripts (run locally)
Open-Meteo ──┘        │  one gzipped JSON Lines file per day
                      ▼
        Unity Catalog Volume  /Volumes/city_pulse/bronze/landing
                      │
                      ▼   SQL files run on a serverless SQL warehouse (run_pipeline.py)
   Bronze (raw + _source_file)  ->  Silver (clean, typed, deduped, rejects)  ->  Gold (3 answer tables)
                                                                                    │
                                                                                    ▼
                                                                         audit.dq_results (8 checks)
                                                                                    │
                                                                                    ▼
                                                                    AI/BI dashboard (dashboards/)
```

The API calls run on my laptop because Databricks Free Edition restricts outbound internet access.

## Tech stack

Python (requests, databricks-sdk), Databricks SQL, Unity Catalog (catalog, schemas, Volume), Delta tables.

## Repository layout

| Path | What it does |
|---|---|
| `extract/fetch_311.py` | Downloads 311 requests, one file per day (backfill or incremental with a 7-day lookback) |
| `extract/fetch_weather.py` | Downloads daily NYC weather, one file per day |
| `extract/upload_to_volume.py` | Uploads new files to the landing Volume |
| `extract/common.py` | Shared helpers: dates, file names, `state.json` watermark |
| `extract/profile_sources.py` | One-off data profiling used to design the cleaning rules |
| `src/00_setup_catalog.sql` | Creates the catalog, schemas and Volume |
| `src/01_bronze.sql` | Loads raw files into Bronze tables with `read_files` |
| `src/02_silver.sql` | Cleans, casts, dedupes and quarantines bad rows |
| `src/03_gold.sql` | Builds one table per business question |
| `src/04_data_quality.sql` | Runs 8 checks into `audit.dq_results` |
| `dashboards/city_pulse.lvdash.json` | Databricks AI/BI dashboard on the 3 Gold tables |
| `run_pipeline.py` | Runs all SQL files in order on the warehouse and prints the check results |
| `docs/` | Data profile, data dictionary, decisions, learning notes, interview Q&A |

## How to run

```powershell
# One-time setup
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
databricks auth login --host https://<your-workspace-url>     # creates the DEFAULT profile

# 1. Extract (first time: backfill a date range; afterwards: no arguments = incremental)
python extract/fetch_311.py --start 2026-09-14 --end 2026-09-22
python extract/fetch_weather.py --start 2026-09-14 --end 2026-12-12

# 2. Upload new files to the Volume
python extract/upload_to_volume.py

# 3. Build Bronze, Silver, Gold and run the data quality checks
python run_pipeline.py
```

**Dashboard:** create it from the JSON file with the Databricks CLI (run in Git Bash). The dashboard queries use
plain table names, and `--dataset-catalog` / `--dataset-schema` tell it they live in `city_pulse.gold`:

```bash
databricks lakeview create --display-name "NYC City Pulse" --warehouse-id <warehouse-id> \
  --dataset-catalog city_pulse --dataset-schema gold \
  --serialized-dashboard "$(cat dashboards/city_pulse.lvdash.json)"
```

It shows 3 KPIs (total requests, requests per day, rainy days) and one section per business question,
with a borough filter.

## Results (data: 2026-09-14 to 2026-09-22, 9 days)

| Layer | Table | Rows |
|---|---|---|
| Bronze | `bronze.nyc_311_raw` | 98,506 |
| Silver | `silver.service_requests` | 98,454 |
| Silver | `silver.service_requests_rejected` (closed before created) | 52 |
| Silver | `silver.weather_daily` | 90 days |

**1. Top complaint by borough:** Illegal Parking is #1 in every borough (Brooklyn 6,615 · Queens 4,918 ·
Bronx 2,536 · Manhattan 2,223 · Staten Island 471).

**2. Agency response times (median / p90 hours to close):** NYPD 1.6 / 7.6 · DSNY 38.1 / 125.4 · DEP 42.2 / 434.1 ·
DOT 72.9 / 449.1 · HPD 171.6 / 537.7 · DPR 256.7 / 1,434.6.
Medians are used because a few very slow requests would distort an average.

**3. Weather:** the 3 rainy days averaged about 10,180 requests a day versus about 11,320 on the 6 dry days.
Noise complaints were about the same. With only 9 days this is a hint, not a conclusion: more days are needed.

All 8 data quality checks pass (`SELECT * FROM city_pulse.audit.dq_results`).

## Data issues found and handled

- HPD writes the same complaint type in UPPERCASE and Title Case (`HEAT/HOT WATER` / `Heat/Hot Water`): normalized in Silver.
- Requests closed before they were created: moved to a rejected table with a `reject_reason`.
- The same request appears in several files when days are re-pulled: deduped in Silver, newest file wins.
- `Unspecified` borough: labelled `UNKNOWN` instead of counting as a sixth borough.

More in [docs/data_profile.md](docs/data_profile.md) and [docs/DECISIONS.md](docs/DECISIONS.md).

## Possible next steps

Longer backfill (the extract supports it, but the API is slow without an app token), Auto Loader for incremental
Bronze, a scheduled Lakeflow Job / GitHub Actions run, pytest tests.

## Data sources and credits

- **NYC 311 Service Requests**: NYC Open Data, dataset `erm2-nwe9`
  (https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9).
- **Weather data by [Open-Meteo.com](https://open-meteo.com/)**, licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Historical data from the Open-Meteo Archive API.
