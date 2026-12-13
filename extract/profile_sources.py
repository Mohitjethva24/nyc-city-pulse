"""
profile_sources.py

Purpose : Explore and profile the two raw data sources before we build anything
          on top of them: NYC 311 service requests and Open-Meteo daily weather.
          The numbers this script prints are the evidence behind
          docs/data_profile.md and the cleaning rules we will apply in Silver.
Inputs  : NYC 311 Socrata API (erm2-nwe9) and the Open-Meteo archive API.
          No keys needed. Date window is passed on the command line.
Outputs : data/profile/profile_results.json  (all metrics, machine readable)
          data/profile/sample_311_<day>.json (one full day of raw 311 rows)
          data/profile/weather_sample.json   (raw weather response)
          The data/ folder is gitignored; nothing here is committed.
Pipeline: Phase 2 (exploration). Runs locally, once, before extraction is built.

Usage:
    python extract/profile_sources.py --start 2026-09-14 --end 2026-12-12 --sample-day 2026-12-01
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

import requests

# --- Source settings ---------------------------------------------------------
NYC_311_URL = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"
WEATHER_URL = "https://archive-api.open-meteo.com/v1/archive"
NYC_LATITUDE = 40.71
NYC_LONGITUDE = -74.01

# Daily weather variables we think could affect complaints
# (rain -> flooding/sewer, heat -> AC/noise, snow -> plowing/heat complaints).
WEATHER_DAILY_VARIABLES = [
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "precipitation_sum",
    "rain_sum",
    "snowfall_sum",
    "wind_speed_10m_max",
]

OUTPUT_DIR = Path("data/profile")
REQUEST_TIMEOUT_SECONDS = 120


# =============================================================================
# Helpers for the 311 (Socrata) API
# =============================================================================

def query_311(params: dict[str, str]) -> list[dict[str, Any]]:
    """Run one SoQL query against the 311 dataset and return the JSON rows.

    SoQL is Socrata's SQL-like query language. Parameters start with "$":
    $select, $where, $group, $order, $limit, $offset. Doing the counting on the
    server means we can profile three months of data (millions of rows)
    without downloading all of it.
    """
    response = requests.get(NYC_311_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()  # fail loudly on 4xx/5xx instead of silently using bad data
    return response.json()


def window_filter(start: date, end: date) -> str:
    """SoQL WHERE clause for created_date between start and end (inclusive days).

    created_date is a "floating timestamp" in Socrata (no timezone), and it is
    local New York time, so we compare against plain date-time strings.
    """
    return (
        f"created_date >= '{start.isoformat()}T00:00:00' "
        f"AND created_date < '{end.isoformat()}T23:59:59.999'"
    )


def count_where(where: str) -> int:
    """Return how many rows match a WHERE clause."""
    rows = query_311({"$select": "count(*) AS n", "$where": where})
    return int(rows[0]["n"])


def count_by(column_expression: str, where: str, limit: int = 50) -> list[dict[str, Any]]:
    """Return row counts grouped by a column (or expression), largest first."""
    return query_311({
        "$select": f"{column_expression} AS value, count(*) AS n",
        "$where": where,
        "$group": column_expression,
        "$order": "n DESC",
        "$limit": str(limit),
    })


def profile_311_window(start: date, end: date) -> dict[str, Any]:
    """Server-side profile of the whole date window: volumes, categories, nulls, oddities."""
    base = window_filter(start, end)
    print(f"Profiling 311 from {start} to {end} ...")

    result: dict[str, Any] = {"window_start": start.isoformat(), "window_end": end.isoformat()}

    # Volume: total rows and rows per day. date_trunc_ymd() cuts a timestamp
    # down to its day, so grouping on it gives one row per calendar day.
    result["total_rows"] = count_where(base)
    per_day = query_311({
        "$select": "date_trunc_ymd(created_date) AS day, count(*) AS n",
        "$where": base,
        "$group": "day",
        "$order": "day",
        "$limit": "1000",
    })
    result["rows_per_day"] = {row["day"][:10]: int(row["n"]) for row in per_day}

    # Uniqueness: is unique_key really unique? If count(*) > distinct keys,
    # the source itself has duplicates and Silver must dedupe.
    distinct = query_311({"$select": "count(distinct unique_key) AS n", "$where": base})
    result["distinct_unique_keys"] = int(distinct[0]["n"])

    # Category distributions (the business dimensions we will report on).
    result["by_borough"] = count_by("borough", base)
    result["by_agency"] = count_by("agency", base)
    result["by_status"] = count_by("status", base)
    result["top_complaint_types"] = count_by("complaint_type", base, limit=40)
    result["distinct_complaint_types"] = len(count_by("complaint_type", base, limit=5000))
    result["by_open_data_channel_type"] = count_by("open_data_channel_type", base)

    # Null / missing checks on columns we depend on.
    null_checks = {
        "closed_date_null": "closed_date IS NULL",
        "borough_null": "borough IS NULL",
        "borough_unspecified": "borough = 'Unspecified'",
        "incident_zip_null": "incident_zip IS NULL",
        "latitude_null": "latitude IS NULL",
        "complaint_type_null": "complaint_type IS NULL",
        "agency_null": "agency IS NULL",
        "resolution_action_updated_date_null": "resolution_action_updated_date IS NULL",
    }
    result["null_counts"] = {
        name: count_where(f"{base} AND {condition}") for name, condition in null_checks.items()
    }

    # Logical / data quality oddities that will become Silver validation rules.
    oddity_checks = {
        # A request cannot be closed before it was opened.
        "closed_before_created": "closed_date < created_date",
        # Closed in exactly the same second it was created: usually an auto-close or a data entry shortcut.
        "closed_equals_created": "closed_date = created_date",
        # Status says closed but there is no closed date.
        "status_closed_but_no_closed_date": "status = 'Closed' AND closed_date IS NULL",
        # Has a closed date but status is not Closed.
        "has_closed_date_but_not_closed": "closed_date IS NOT NULL AND status != 'Closed'",
        # Timestamps at exactly midnight suggest the time part is missing (date only).
        "created_at_exact_midnight": "date_extract_hh(created_date) = 0 AND date_extract_mm(created_date) = 0 "
                                     "AND date_extract_ss(created_date) = 0",
        # Closed dates in the future relative to the end of the window.
        "closed_after_window_end": f"closed_date > '{end.isoformat()}T23:59:59.999'",
        # Coordinates outside a generous NYC bounding box.
        "latitude_outside_nyc": "latitude IS NOT NULL AND (latitude < 40.4 OR latitude > 41.0)",
        "longitude_outside_nyc": "longitude IS NOT NULL AND (longitude < -74.3 OR longitude > -73.6)",
    }
    result["oddity_counts"] = {
        name: count_where(f"{base} AND {condition}") for name, condition in oddity_checks.items()
    }

    # Resolution time (closed minus created) is computed in Python on the
    # one-day sample instead, in profile_311_sample(): SoQL has no simple
    # function for the difference between two timestamps.
    return result


def fetch_311_day(day: date, page_size: int = 50000) -> list[dict[str, Any]]:
    """Download every raw row for one day, paging with $limit/$offset.

    $order on unique_key makes paging stable: without a fixed order, Socrata
    can return rows in a different order per page and we could skip or repeat rows.
    """
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = query_311({
            "$where": window_filter(day, day),
            "$order": "unique_key",
            "$limit": str(page_size),
            "$offset": str(offset),
        })
        rows.extend(page)
        if len(page) < page_size:
            break
        offset += page_size
    return rows


def profile_311_sample(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Column-level profile of one day of raw rows: fill rate, distinct values, formats."""
    total = len(rows)
    # Socrata leaves a key out of the JSON when the value is null, so the set
    # of columns can differ from row to row. Collect the union of all keys.
    all_columns = sorted({key for row in rows for key in row})

    columns: dict[str, Any] = {}
    for column in all_columns:
        values = [row[column] for row in rows if column in row and row[column] not in ("", None)]
        value_types = Counter(type(value).__name__ for value in values)
        distinct_values = Counter(str(value) for value in values)
        columns[column] = {
            "filled": len(values),
            "fill_rate_pct": round(100 * len(values) / total, 1) if total else 0.0,
            "distinct": len(distinct_values),
            "json_types": dict(value_types),
            "examples": [value for value, _ in distinct_values.most_common(5)],
            "max_length": max((len(str(v)) for v in values), default=0),
        }

    # Specific format checks that matter for Silver.
    zips = [row.get("incident_zip", "") for row in rows if row.get("incident_zip")]
    bad_zips = [z for z in zips if not (len(z) == 5 and z.isdigit())]

    # Resolution time in hours for closed rows (created and closed are ISO strings).
    hours: list[float] = []
    for row in rows:
        if row.get("closed_date"):
            created = datetime.fromisoformat(row["created_date"])
            closed = datetime.fromisoformat(row["closed_date"])
            hours.append((closed - created).total_seconds() / 3600)
    hours.sort()

    def percentile(sorted_values: list[float], pct: float) -> float | None:
        if not sorted_values:
            return None
        index = min(len(sorted_values) - 1, int(pct / 100 * len(sorted_values)))
        return round(sorted_values[index], 2)

    # Does agency_name agree with agency? CLAUDE.md flags agency_name as unreliable.
    agency_name_pairs = Counter(
        (row.get("agency"), row.get("agency_name")) for row in rows
    )

    return {
        "row_count": total,
        "column_count": len(all_columns),
        "columns": columns,
        "incident_zip_bad_format_count": len(bad_zips),
        "incident_zip_bad_format_examples": Counter(bad_zips).most_common(10),
        "resolution_hours": {
            "closed_rows": len(hours),
            "negative": sum(1 for h in hours if h < 0),
            "p10": percentile(hours, 10),
            "p50": percentile(hours, 50),
            "p90": percentile(hours, 90),
            "p99": percentile(hours, 99),
            "max": round(hours[-1], 2) if hours else None,
        },
        "agency_vs_agency_name": [
            {"agency": a, "agency_name": n, "rows": c} for (a, n), c in agency_name_pairs.most_common(40)
        ],
    }


# =============================================================================
# Weather (Open-Meteo)
# =============================================================================

def fetch_weather(start: date, end: date) -> dict[str, Any]:
    """Download daily weather for New York for the window."""
    params = {
        "latitude": NYC_LATITUDE,
        "longitude": NYC_LONGITUDE,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": ",".join(WEATHER_DAILY_VARIABLES),
        # Daily values are aggregated over local New York days, so they line up
        # with 311 created_date, which is also New York local time.
        "timezone": "America/New_York",
    }
    response = requests.get(WEATHER_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def profile_weather(payload: dict[str, Any]) -> dict[str, Any]:
    """Shape, units, nulls and ranges of the daily weather response."""
    daily = payload["daily"]
    days = daily["time"]
    variables: dict[str, Any] = {}
    for name in WEATHER_DAILY_VARIABLES:
        values = daily.get(name, [])
        present = [v for v in values if v is not None]
        null_days = [days[i] for i, v in enumerate(values) if v is None]
        variables[name] = {
            "unit": payload.get("daily_units", {}).get(name),
            "nulls": len(null_days),
            "null_days": null_days,
            "min": min(present) if present else None,
            "max": max(present) if present else None,
            "zero_days": sum(1 for v in present if v == 0),
        }
    return {
        "top_level_keys": sorted(payload.keys()),
        "returned_latitude": payload.get("latitude"),
        "returned_longitude": payload.get("longitude"),
        "elevation": payload.get("elevation"),
        "timezone": payload.get("timezone"),
        "day_count": len(days),
        "first_day": days[0] if days else None,
        "last_day": days[-1] if days else None,
        "variables": variables,
    }


# =============================================================================
# Main
# =============================================================================

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Profile the 311 and weather sources.")
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="First day, YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="Last day, YYYY-MM-DD")
    parser.add_argument("--sample-day", type=date.fromisoformat, required=True,
                        help="One day to download in full for column-level checks")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {"nyc_311_window": profile_311_window(args.start, args.end)}

    print(f"Downloading full 311 sample for {args.sample_day} ...")
    sample_rows = fetch_311_day(args.sample_day)
    sample_path = OUTPUT_DIR / f"sample_311_{args.sample_day.isoformat()}.json"
    sample_path.write_text(json.dumps(sample_rows, indent=1), encoding="utf-8")
    results["nyc_311_sample"] = profile_311_sample(sample_rows)
    results["nyc_311_sample"]["sample_day"] = args.sample_day.isoformat()

    print("Downloading weather ...")
    weather_payload = fetch_weather(args.start, args.end)
    (OUTPUT_DIR / "weather_sample.json").write_text(json.dumps(weather_payload, indent=1), encoding="utf-8")
    results["weather"] = profile_weather(weather_payload)

    results_path = OUTPUT_DIR / "profile_results.json"
    results_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Done. Results written to {results_path}")


if __name__ == "__main__":
    main()
