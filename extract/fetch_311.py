"""
fetch_311.py

Purpose : Download NYC 311 service requests from the Socrata API, one file per
          created day, written as gzipped JSON Lines exactly as the API
          returned them (no cleaning here; that is Silver's job).
Inputs  : https://data.cityofnewyork.us/resource/erm2-nwe9.json (no key needed;
          SOCRATA_APP_TOKEN in .env is optional and only raises rate limits).
          state.json for incremental runs.
Outputs : data/raw/nyc_311/<day>/nyc_311_<day>_<run_id>.json.gz
          Updated state.json (nyc_311.last_extracted_date).
Pipeline: Extract. Next step: upload_to_volume.py copies the files to
          /Volumes/city_pulse/bronze/landing, where Auto Loader picks them up.

Usage:
    # Backfill a date range (first run)
    python extract/fetch_311.py --start 2026-09-14 --end 2026-12-12
    # Daily incremental run: continue from state.json and re-pull the last 7 days
    python extract/fetch_311.py
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import date, timedelta
from typing import Any

import requests
from dotenv import load_dotenv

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

SOURCE = "nyc_311"
API_URL = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"
PAGE_SIZE = 50_000          # Socrata's maximum rows per request
REQUEST_TIMEOUT_SECONDS = 120
MAX_ATTEMPTS = 5            # retries for throttling (429) and server errors (5xx)

log = logging.getLogger(__name__)


def build_session() -> requests.Session:
    """One HTTP session for all requests (reuses the connection, which is faster).

    If SOCRATA_APP_TOKEN is set we send it as a header. Without it the API
    still works but throttles harder. The token value is never logged.
    """
    session = requests.Session()
    app_token = os.getenv("SOCRATA_APP_TOKEN")
    if app_token:
        session.headers["X-App-Token"] = app_token
    return session


def get_with_retry(session: requests.Session, params: dict[str, str]) -> list[dict[str, Any]]:
    """GET one page, retrying with a growing wait on 429 / 5xx / network errors.

    Public APIs fail now and then. Without retries, one hiccup would kill a
    90-day backfill. We wait 2, 4, 8, 16 seconds between attempts ("exponential backoff").
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = session.get(API_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
            response.raise_for_status()  # other 4xx errors are our fault: fail immediately
            return response.json()
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as error:
            is_client_error = (
                isinstance(error, requests.HTTPError)
                and error.response is not None
                and 400 <= error.response.status_code < 500
                and error.response.status_code != 429
            )
            if is_client_error or attempt == MAX_ATTEMPTS:
                raise
            wait_seconds = 2 ** attempt
            log.warning("Request failed (%s), retry %d/%d in %ds", error, attempt, MAX_ATTEMPTS - 1, wait_seconds)
            time.sleep(wait_seconds)
    raise RuntimeError("unreachable")  # the loop always returns or raises


def fetch_day(session: requests.Session, day: date) -> list[dict[str, Any]]:
    """Download every request created on one New York calendar day.

    The filter is half-open: created_date >= day AND < next day. That way a
    request at exactly midnight belongs to exactly one day, never two or zero.
    We page with $limit/$offset and a fixed $order on unique_key, so rows
    cannot shift between pages while we read.
    """
    next_day = day + timedelta(days=1)
    where = f"created_date >= '{day.isoformat()}T00:00:00' AND created_date < '{next_day.isoformat()}T00:00:00'"

    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = get_with_retry(session, {
            "$where": where,
            "$order": "unique_key",
            "$limit": str(PAGE_SIZE),
            "$offset": str(offset),
        })
        rows.extend(page)
        if len(page) < PAGE_SIZE:   # a short page means we reached the end
            return rows
        offset += PAGE_SIZE


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract NYC 311 requests, one file per day.")
    parser.add_argument("--start", type=date.fromisoformat, help="First day (backfill). Omit for incremental.")
    parser.add_argument("--end", type=date.fromisoformat, help="Last day. Default: yesterday in New York.")
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                        help="Incremental runs re-pull this many recent days (default 7).")
    return parser.parse_args()


def main() -> None:
    setup_logging()
    load_dotenv()
    args = parse_args()

    state = load_state()
    start, end = resolve_window(SOURCE, args.start, args.end, args.lookback_days, state)
    run_id = new_run_id()
    log.info("Extracting %s from %s to %s (run %s)", SOURCE, start, end, run_id)

    session = build_session()
    total_rows = 0
    for day in date_range(start, end):
        rows = fetch_day(session, day)
        if not rows:
            # No rows usually means the source hasn't published that day yet.
            # We skip the file; the next run's lookback will pick the day up.
            log.warning("%s: 0 rows, no file written", day)
            continue
        path = raw_file_path(SOURCE, day, run_id)
        count = write_json_lines_gz(path, rows)
        total_rows += count
        log.info("%s: %6d rows -> %s", day, count, path.name)

    # Only after every day succeeded do we move the watermark forward.
    # If the run crashes halfway, the next run simply starts from the old watermark again.
    # We re-read state.json first: another script may have saved its own progress
    # while we were downloading, and we must not overwrite that with our old copy.
    state = load_state()
    record_extraction(state, SOURCE, end, run_id)
    save_state(state)
    log.info("Done: %d rows over %d days", total_rows, len(date_range(start, end)))


if __name__ == "__main__":
    main()
