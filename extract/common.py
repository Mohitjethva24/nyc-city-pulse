"""
common.py

Purpose : Small helpers shared by the extract scripts: date windows in New York
          time, run ids, local file paths, writing gzipped JSON Lines, and the
          state.json file that remembers how far we have extracted.
Inputs  : state.json (optional, created on the first run).
Outputs : Nothing by itself; used by fetch_311.py, fetch_weather.py and
          upload_to_volume.py.
Pipeline: Extract layer (runs locally / in GitHub Actions, before Databricks).
"""

from __future__ import annotations

import gzip
import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

# --- Shared settings ---------------------------------------------------------
# 311 timestamps and our weather days are both New York local time, so "today"
# and "yesterday" must be calculated in New York, not in the laptop's or the
# GitHub runner's timezone (runners use UTC).
NEW_YORK = ZoneInfo("America/New_York")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"          # local staging area (gitignored)
STATE_FILE = PROJECT_ROOT / "state.json"         # extraction progress (gitignored)

# How many days back the daily run re-reads. 311 records keep changing after
# they are created (23% of rows changed within a week in our profile), and the
# newest day is always incomplete, so we re-pull recent days every run.
DEFAULT_LOOKBACK_DAYS = 7


def setup_logging() -> None:
    """Print timestamped log lines. We never log secrets, only dates and counts."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


# =============================================================================
# Dates
# =============================================================================

def yesterday_in_new_york() -> date:
    """Most recent full calendar day in New York. Today is still in progress, so we never extract it."""
    return datetime.now(NEW_YORK).date() - timedelta(days=1)


def date_range(start: date, end: date) -> list[date]:
    """Every day from start to end, both included."""
    if end < start:
        return []
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def resolve_window(
    source: str,
    start: date | None,
    end: date | None,
    lookback_days: int,
    state: dict[str, Any],
) -> tuple[date, date]:
    """Work out which days to extract.

    - Backfill: the caller passes --start (and maybe --end). We use them as given.
    - Incremental (no --start): continue from the last extracted day in state.json,
      but always go back at least `lookback_days` so recent days get refreshed.
      Taking the earlier of the two also fills any gap if the job missed some runs.
    """
    end = end or yesterday_in_new_york()
    if start is not None:
        return start, end

    last_extracted = state.get(source, {}).get("last_extracted_date")
    if last_extracted is None:
        raise SystemExit(
            f"No state found for '{source}'. Run a backfill first with --start YYYY-MM-DD."
        )
    next_new_day = date.fromisoformat(last_extracted) + timedelta(days=1)
    lookback_start = end - timedelta(days=lookback_days - 1)
    return min(next_new_day, lookback_start), end


# =============================================================================
# Run ids and file paths
# =============================================================================

def new_run_id() -> str:
    """A UTC timestamp like 20261213T194200Z that identifies one extraction run.

    It goes into every file name, so re-pulling a day creates a new file instead
    of overwriting the old one. Bronze keeps every version and Silver picks the newest.
    """
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def raw_file_path(source: str, day: date, run_id: str) -> Path:
    """Local path for one day of one source, e.g.
    data/raw/nyc_311/2026-12-01/nyc_311_2026-12-01_20261213T194200Z.json.gz
    The same relative path is used inside the Volume.
    """
    return RAW_DIR / source / day.isoformat() / f"{source}_{day.isoformat()}_{run_id}.json.gz"


# =============================================================================
# Writing files
# =============================================================================

def write_json_lines_gz(path: Path, records: Iterable[dict[str, Any]]) -> int:
    """Write records as gzipped JSON Lines (one JSON object per line). Returns the row count.

    Why JSON Lines: Spark/Auto Loader reads one record per line in parallel,
    with no need for the slower multiLine mode that a big JSON array requires.
    Why gzip: raw 311 JSON compresses roughly 10x, and Spark decompresses
    .gz files automatically based on the file extension.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for record in records:
            # ensure_ascii=False keeps characters like "é" readable instead of "é".
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            count += 1
    return count


# =============================================================================
# state.json
# =============================================================================

def load_state() -> dict[str, Any]:
    """Read state.json, or start with an empty state on the first run."""
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict[str, Any]) -> None:
    """Write state.json safely: write to a temp file first, then swap it in.

    If the script crashes halfway through writing, the old state.json stays intact.
    """
    temp_file = STATE_FILE.with_suffix(".json.tmp")
    temp_file.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    temp_file.replace(STATE_FILE)


def record_extraction(state: dict[str, Any], source: str, end: date, run_id: str) -> None:
    """Move the source's watermark forward after a successful run.

    The watermark (last_extracted_date) only ever moves forward: a backfill
    of older dates must not make the next incremental run start too early.
    """
    source_state = state.setdefault(source, {})
    previous = source_state.get("last_extracted_date")
    if previous is None or end.isoformat() > previous:
        source_state["last_extracted_date"] = end.isoformat()
    source_state["last_run_id"] = run_id
    source_state["last_run_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
