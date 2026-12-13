# NYC City Pulse

An end-to-end data engineering pipeline on real, messy public data: NYC 311 service requests joined with
daily weather, built on Databricks with the medallion architecture.

> **Status:** Phases 1 (setup) and 2 (data profiling) complete. Extraction, transformations and dashboard are in progress.
> See [docs/data_profile.md](docs/data_profile.md) for what the raw data looks like and
> [docs/data_dictionary.md](docs/data_dictionary.md) for every source field.

## Business questions

1. Which complaint types are most common in each borough?
2. How quickly do city agencies respond and close requests?
3. Does the weather (rain, heat, cold, snow) change what New Yorkers complain about?

## Architecture

```
NYC 311 API ─┐
             ├─> Python extract (local / GitHub Actions)
Open-Meteo ──┘        │
                      ▼
        Unity Catalog Volume  /Volumes/city_pulse/bronze/landing   (raw JSON, one file per day)
                      │
                      ▼
   Bronze (raw, Auto Loader)  ->  Silver (clean, validated, deduped)  ->  Gold (star schema + aggregates)
                                                                                  │
                                                                                  ▼
                                                                              Dashboard
```

The API calls run outside Databricks because Databricks Free Edition restricts outbound internet access.

## Tech stack

Python, PySpark, Spark SQL, Databricks (Free Edition, serverless), Unity Catalog, Auto Loader, Delta Lake,
Databricks Asset Bundles, Lakeflow Jobs, GitHub Actions, pytest.

## Repository layout

| Folder | Contents |
|---|---|
| `extract/` | Python scripts that call the APIs and upload files to the Volume, plus `profile_sources.py` for data profiling |
| `src/` | Databricks SQL and PySpark code for each pipeline step, numbered in run order |
| `tests/` | pytest unit tests |
| `dashboards/` | Dashboard definition |
| `docs/` | Data profile, data dictionary, design decisions, learning notes |
| `.github/workflows/` | Scheduled daily run |

## Local setup

```powershell
# 1. Python environment
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. Secrets: copy the template and fill in your workspace URL and token
copy .env.example .env

# 3. Databricks CLI
winget install Databricks.DatabricksCLI
databricks auth login --host https://<your-workspace-url>
```

Then run `src/00_setup_catalog.sql` once in the Databricks SQL editor to create the catalog, schemas and Volume.

## Data sources and credits

- **NYC 311 Service Requests**: NYC Open Data, dataset `erm2-nwe9`
  (https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9).
- **Weather data by [Open-Meteo.com](https://open-meteo.com/)**, licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Historical data from the Open-Meteo Archive API.
