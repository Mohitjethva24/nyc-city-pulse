"""
run_pipeline.py

Purpose : Run the whole Databricks side of the pipeline from my laptop:
          the SQL files in src/ in order (setup, Bronze, Silver, Gold, data quality)
          on the SQL warehouse, then print the data quality results.
Inputs  : src/00_setup_catalog.sql ... src/04_data_quality.sql
          Databricks credentials (DEFAULT profile in ~/.databrickscfg, or
          DATABRICKS_HOST / DATABRICKS_TOKEN in .env).
          Optional DATABRICKS_WAREHOUSE_ID in .env, otherwise the first warehouse is used.
Outputs : All tables in city_pulse.bronze / silver / gold / audit.
Pipeline: Runs after extract/fetch_*.py and extract/upload_to_volume.py.

Usage:
    python run_pipeline.py
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementState
from dotenv import load_dotenv

SQL_FILES = [
    "src/00_setup_catalog.sql",
    "src/01_bronze.sql",
    "src/02_silver.sql",
    "src/03_gold.sql",
    "src/04_data_quality.sql",
]


def split_statements(sql_text: str) -> list[str]:
    """Split a .sql file into single statements.

    The Statement Execution API runs one statement per call, so we cut the
    file at every semicolon that ends a line, and skip pieces that are only comments.
    """
    pieces = re.split(r";\s*(?:\n|$)", sql_text)
    statements = []
    for piece in pieces:
        code_lines = [line for line in piece.splitlines() if line.strip() and not line.strip().startswith("--")]
        if code_lines:
            statements.append(piece.strip())
    return statements


def run_statement(client: WorkspaceClient, warehouse_id: str, statement: str) -> list[list[str]]:
    """Send one statement to the warehouse, wait until it finishes, return any result rows."""
    response = client.statement_execution.execute_statement(
        statement=statement, warehouse_id=warehouse_id, wait_timeout="50s"
    )
    # Long statements keep running after the 50 second wait, so we check back every few seconds.
    while response.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(3)
        response = client.statement_execution.get_statement(response.statement_id)

    if response.status.state != StatementState.SUCCEEDED:
        raise RuntimeError(f"Statement failed: {response.status.error.message if response.status.error else response.status.state}")
    if response.result and response.result.data_array:
        return response.result.data_array
    return []


def main() -> None:
    load_dotenv()
    # Empty values copied from .env.example would hide the DEFAULT profile, so drop them.
    for name in ("DATABRICKS_HOST", "DATABRICKS_TOKEN", "DATABRICKS_WAREHOUSE_ID"):
        if os.environ.get(name) == "":
            del os.environ[name]

    client = WorkspaceClient()
    warehouse_id = os.getenv("DATABRICKS_WAREHOUSE_ID") or next(iter(client.warehouses.list())).id

    for sql_file in SQL_FILES:
        statements = split_statements(Path(sql_file).read_text(encoding="utf-8"))
        print(f"{sql_file}: {len(statements)} statement(s)")
        for statement in statements:
            started = time.time()
            run_statement(client, warehouse_id, statement)
            # Show the first real line of SQL (skipping comments) so we can see which statement ran.
            first_line = next(line for line in statement.splitlines() if line.strip() and not line.strip().startswith("--"))
            print(f"  ok ({time.time() - started:4.1f}s) {first_line.strip()[:70]}")

    print("\nData quality results:")
    for check_name, bad_rows, result in run_statement(
        client, warehouse_id, "SELECT check_name, bad_rows, result FROM city_pulse.audit.dq_results ORDER BY check_name"
    ):
        print(f"  {result:4}  {check_name} (bad rows: {bad_rows})")


if __name__ == "__main__":
    main()
