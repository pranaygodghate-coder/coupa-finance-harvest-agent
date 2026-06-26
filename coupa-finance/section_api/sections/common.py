"""Shared infrastructure for all section handlers.

Holds the things every section needs but that must NOT live in the router:
  - .env-driven configuration (project, dataset/table names)
  - a single shared BigQuery client
  - small value-formatting helpers
  - generic query helpers (run one parameterized row, fetch a column list)

Each section module (hero.py, value_snapshot.py, ...) imports from here and
exposes a `fetch(customer_name) -> dict | None` function. section_api.py only
routes to those functions and never builds SQL itself.
"""

import os
import json
import logging
from typing import Any, Optional

from dotenv import load_dotenv
from google.cloud import bigquery

# Load .env FIRST so every setting below can come from it.
load_dotenv()

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("section_api")

# ── Configuration (all overridable via .env) ─────────────────────────────────
PROJECT = os.environ.get("GCP_PROJECT_ID")
if not PROJECT:
    raise ValueError("GOOGLE_PROJECT environment variable not set")

BASE_DATASET_NAME = os.environ.get("BASE_DATASET_NAME", "coupa_qbr_data")
BASE_TABLE_NAME = os.environ.get("BASE_TABLE_NAME", "qbr_dashboard")
COUPA_FINANCE_DATASET_NAME = os.environ.get("COUPA_FINANCE_DATASET_NAME", "coupa_finance")
HERO_TABLE_NAME = os.environ.get("HERO_TABLE_NAME", "header_data")
USAGE_TABLE_NAME = os.environ.get("USAGE_TABLE_NAME", "usage_data")
VALUE_SNAPSHOT_TABLE_NAME = os.environ.get("VALUE_SNAPSHOT_TABLE_NAME", "value_snapshot")
COUPA_PAY_DERIVED_TABLE_NAME = os.environ.get("COUPA_PAY_DERIVED_TABLE_NAME", "coupa_pay_volumes_derived")
PRODUCT_MAPPING_TABLE_NAME = os.environ.get("PRODUCT_MAPPING_TABLE_NAME", "product_mapping")

# One shared client for the whole service.
client = bigquery.Client(project=PROJECT)


# ── Table reference helpers ───────────────────────────────────────────────────

def qbr_table() -> str:
    return f"`{PROJECT}.{BASE_DATASET_NAME}.{BASE_TABLE_NAME}`"


def coupa_finance_table(table_name: str) -> str:
    return f"`{PROJECT}.{COUPA_FINANCE_DATASET_NAME}.{table_name}`"


# ── Value-formatting helpers ──────────────────────────────────────────────────

def replace_nulls_with_na(value: Any) -> Any:
    if value is None:
        return "N/A"
    if isinstance(value, list):
        return [replace_nulls_with_na(item) for item in value]
    if isinstance(value, dict):
        return {key: replace_nulls_with_na(item) for key, item in value.items()}
    return value


def to_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def to_optional_float(value: Any) -> Any:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def pct_change(current: float, base: float) -> float:
    if base == 0:
        return 0.0
    return ((current - base) / base) * 100.0


def to_percent(value: float) -> float:
    return value * 100.0


# ── Query helpers ─────────────────────────────────────────────────────────────

def _customer_job_config(customer_name: str) -> bigquery.QueryJobConfig:
    return bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("customer_name", "STRING", customer_name)
        ]
    )


def run_single_row(query: str, customer_name: str) -> Optional[dict]:
    """Run a @customer_name-parameterized query and return the first row as a dict (or None)."""
    rows = list(client.query(query, job_config=_customer_job_config(customer_name)).result())
    if not rows:
        return None
    return dict(rows[0].items())


def normalize(payload: dict) -> dict:
    """JSON-serialize (handling dates) then replace nulls with 'N/A'."""
    serializable = json.loads(json.dumps(payload, default=str))
    return replace_nulls_with_na(serializable)


def fetch_columns(columns: list, table_ref: str, where_clause: str, customer_name: str) -> Optional[dict]:
    """Generic single-row column fetch shared by simple sections.

    Returns the normalized row dict, or None when the customer is not found.
    """
    columns_str = ", ".join(columns)
    query = f"""
        SELECT {columns_str}
        FROM {table_ref}
        {where_clause}
        LIMIT 1
    """
    row = run_single_row(query, customer_name)
    if row is None:
        return None
    return normalize(row)
