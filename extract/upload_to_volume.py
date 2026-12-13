"""
upload_to_volume.py

Purpose : Copy the extracted raw files from data/raw/ into the Unity Catalog
          landing Volume, keeping the same folder structure. Files that were
          already uploaded are skipped, so the script is safe to run again.
Inputs  : data/raw/<source>/<day>/*.json.gz (written by fetch_311.py / fetch_weather.py)
          Databricks credentials: DATABRICKS_HOST + DATABRICKS_TOKEN from .env,
          or the DEFAULT profile in ~/.databrickscfg (or --profile NAME).
          state.json (list of uploaded files).
Outputs : /Volumes/city_pulse/bronze/landing/<source>/<day>/<file>
          Updated state.json (uploaded_files).
Pipeline: Last extract step. Next: Bronze (Auto Loader) reads these files.

Usage:
    python extract/upload_to_volume.py              # upload everything new
    python extract/upload_to_volume.py --dry-run    # just list what would be uploaded
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import AlreadyExists, ResourceAlreadyExists
from dotenv import load_dotenv

from common import RAW_DIR, load_state, save_state, setup_logging

DEFAULT_VOLUME_PATH = "/Volumes/city_pulse/bronze/landing"

log = logging.getLogger(__name__)


def build_client(profile: str | None) -> WorkspaceClient:
    """Connect to the workspace.

    WorkspaceClient() looks for credentials in this order: DATABRICKS_HOST /
    DATABRICKS_TOKEN environment variables (GitHub Actions), then the DEFAULT
    profile in ~/.databrickscfg (my laptop). Empty values copied from
    .env.example would confuse that lookup, so we remove them first.
    """
    for name in ("DATABRICKS_HOST", "DATABRICKS_TOKEN"):
        if os.environ.get(name, None) == "":
            del os.environ[name]
    if profile:
        return WorkspaceClient(profile=profile)
    return WorkspaceClient()


def find_local_files() -> list[Path]:
    """All raw files waiting in the local staging folder, oldest day first."""
    return sorted(RAW_DIR.rglob("*.json.gz"))


def to_volume_path(local_file: Path, volume_path: str) -> str:
    """data/raw/nyc_311/2026-12-01/x.json.gz -> /Volumes/.../landing/nyc_311/2026-12-01/x.json.gz

    as_posix() turns Windows backslashes into the forward slashes the Volume expects.
    """
    relative = local_file.relative_to(RAW_DIR).as_posix()
    return f"{volume_path.rstrip('/')}/{relative}"


def upload_file(client: WorkspaceClient, local_file: Path, target: str) -> bool:
    """Upload one file. Returns False if it already existed in the Volume.

    overwrite=False on purpose: every extraction run writes new file names,
    so an existing file means it was uploaded before (perhaps state.json was
    lost). We never silently replace raw data that Bronze may already have read.
    The Files API creates missing parent folders by itself.
    """
    try:
        with local_file.open("rb") as handle:
            client.files.upload(target, handle, overwrite=False)
        return True
    except (AlreadyExists, ResourceAlreadyExists):
        return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Upload extracted files to the landing Volume.")
    parser.add_argument("--profile", help="Databricks CLI profile name (default: env vars, then DEFAULT)")
    parser.add_argument("--dry-run", action="store_true", help="List files without uploading")
    return parser.parse_args()


def main() -> None:
    setup_logging()
    load_dotenv()
    args = parse_args()
    volume_path = os.getenv("VOLUME_PATH") or DEFAULT_VOLUME_PATH

    state = load_state()
    already_uploaded = set(state.get("uploaded_files", []))

    # Compare by the relative path (e.g. "nyc_311/2026-12-01/x.json.gz").
    pending = [f for f in find_local_files() if f.relative_to(RAW_DIR).as_posix() not in already_uploaded]
    log.info("%d files to upload to %s (%d already uploaded)", len(pending), volume_path, len(already_uploaded))
    if args.dry_run or not pending:
        for local_file in pending:
            log.info("would upload %s", to_volume_path(local_file, volume_path))
        return

    client = build_client(args.profile)
    uploaded, skipped = 0, 0
    for local_file in pending:
        target = to_volume_path(local_file, volume_path)
        if upload_file(client, local_file, target):
            uploaded += 1
            log.info("uploaded %s", target)
        else:
            skipped += 1
            log.warning("already in Volume, skipped %s", target)

        # Save after every file, so if the upload dies halfway, the next run
        # continues where it stopped instead of starting over.
        already_uploaded.add(local_file.relative_to(RAW_DIR).as_posix())
        state["uploaded_files"] = sorted(already_uploaded)
        save_state(state)

    log.info("Done: %d uploaded, %d already present", uploaded, skipped)


if __name__ == "__main__":
    main()
