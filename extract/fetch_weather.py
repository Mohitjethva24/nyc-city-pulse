"""
fetch_weather.py

Purpose : Download daily New York weather from the Open-Meteo archive API and
          write one file per day, keeping the API's original response shape.
Inputs  : https://archive-api.open-meteo.com/v1/archive (no key needed),
          New York point lat 40.71 / lon -74.01, daily values in New York time.
          state.json for incremental runs.
Outputs : data/raw/weather/<day>/weather_<day>_<run_id>.json.gz
          Updated state.json (weather.last_extracted_date).
Pipeline: Extract. Next step: upload_to_volume.py, then Auto Loader in Bronze.

Weather data by Open-Meteo.com, licensed under CC BY 4.0.

Usage:
    python extract/fetch_weather.py --start 2026-09-14 --end 2026-12-12   # backfill
    python extract/fetch_weather.py                                       # incremental
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import date
from typing import Any

import requests

from common import (
    DEFAULT_LOOKBACK_DAYS,
    date_range,
    load_state,
    new_run_id,
    raw_file_path,
    record_extraction,
    resolve_window,
    save_state,
    setup_logging,
    write_json_lines_gz,
)

SOURCE = "weather"
API_URL = "https://archive-api.open-meteo.com/v1/archive"
NYC_LATITUDE = 40.71
NYC_LONGITUDE = -74.01
DAILY_VARIABLES = [
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "precipitation_sum",
    "rain_sum",
    "snowfall_sum",
    "wind_speed_10m_max",
]
REQUEST_TIMEOUT_SECONDS = 60
MAX_ATTEMPTS = 4

log = logging.getLogger(__name__)


def fetch_weather(start: date, end: date) -> dict[str, Any]:
    """Get daily weather for the whole window in one request (Open-Meteo allows long ranges).

    timezone=America/New_York makes each "day" a New York calendar day, so it
    lines up with 311 created_date in the join later.
    """
    params = {
        "latitude": NYC_LATITUDE,
        "longitude": NYC_LONGITUDE,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": ",".join(DAILY_VARIABLES),
        "timezone": "America/New_York",
    }
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(API_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            return response.json()
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as error:
            if attempt == MAX_ATTEMPTS:
                raise
            wait_seconds = 2 ** attempt
            log.warning("Weather request failed (%s), retry in %ds", error, wait_seconds)
            time.sleep(wait_seconds)
    raise RuntimeError("unreachable")


def split_by_day(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Cut the multi-day response into one response-shaped object per day.

    The API returns columns: daily.time = [d1, d2, ...] and one array per
    variable in the same order. For day i we keep element i of every array,
    so each file still looks exactly like a 1-day API response (arrays of length 1).
    Turning columns into rows is left to Silver, so Bronze stores the source's own shape.
    """
    daily = payload["daily"]
    metadata = {key: value for key, value in payload.items() if key != "daily"}

    per_day: dict[str, dict[str, Any]] = {}
    for index, day in enumerate(daily["time"]):
        one_day = {variable: [values[index]] for variable, values in daily.items()}
        per_day[day] = {**metadata, "daily": one_day}
    return per_day


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract daily NYC weather, one file per day.")
    parser.add_argument("--start", type=date.fromisoformat, help="First day (backfill). Omit for incremental.")
    parser.add_argument("--end", type=date.fromisoformat, help="Last day. Default: yesterday in New York.")
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                        help="Incremental runs re-pull this many recent days (default 7).")
    return parser.parse_args()


def main() -> None:
    setup_logging()
    args = parse_args()

    state = load_state()
    start, end = resolve_window(SOURCE, args.start, args.end, args.lookback_days, state)
    run_id = new_run_id()
    log.info("Extracting %s from %s to %s (run %s)", SOURCE, start, end, run_id)

    payload = fetch_weather(start, end)
    for day_text, day_payload in split_by_day(payload).items():
        # A missing value comes back as null. We still write the file (raw is raw),
        # but warn, because Silver will need to handle it.
        nulls = [name for name in DAILY_VARIABLES if day_payload["daily"].get(name, [None])[0] is None]
        if nulls:
            log.warning("%s: null values for %s", day_text, ", ".join(nulls))
        path = raw_file_path(SOURCE, date.fromisoformat(day_text), run_id)
        write_json_lines_gz(path, [day_payload])
        log.info("%s -> %s", day_text, path.name)

    # Re-read state.json so we don't overwrite progress another script saved meanwhile.
    state = load_state()
    record_extraction(state, SOURCE, end, run_id)
    save_state(state)
    log.info("Done: %d days", len(payload["daily"]["time"]))


if __name__ == "__main__":
    main()
