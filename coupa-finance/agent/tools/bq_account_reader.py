import json
import logging
import os
import time
from threading import Lock
from typing import List

from google.cloud import bigquery
from google.adk.tools import ToolContext

from dotenv import load_dotenv
import os

load_dotenv()
# Session-state key used to hand the raw BigQuery payload to downstream tools
# (e.g. generate_qbr_ppt) WITHOUT round-tripping the large blob through the LLM.
STATE_KEY_BQ_ACCOUNT_DATA = "bq_account_data"


BQ_PROJECT_ID = os.getenv("GCP_PROJECT_ID")
BQ_DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE","")
BQ_TABLE_ENTITLEMENT = os.getenv("BQ_TABLE_ENTITLEMENT", "product_entitlement")
BQ_TABLE_HEADER = os.getenv("BQ_TABLE_HEADER", "header_data")
BQ_TABLE_USAGE = os.getenv("BQ_TABLE_USAGE", "usage_data")
BQ_TABLE_VALUE_SNAPSHOT = os.getenv("BQ_TABLE_VALUE_SNAPSHOT", "value_snapshot")
BQ_TABLE_MAPPING = os.getenv("BQ_TABLE_MAPPING", "product_mapping")
_CACHE_TTL_SECONDS = int(os.getenv("BQ_ACCOUNT_CACHE_TTL_SECONDS", "900"))
_BQ_QUERY_TIMEOUT_SECONDS = float(os.getenv("BQ_QUERY_TIMEOUT_SECONDS", "45"))

_BQ_READ_CACHE: dict[tuple[str, int], tuple[float, str]] = {}
_BQ_READ_CACHE_LOCK = Lock()
logger = logging.getLogger(__name__)


def _rows_to_json_lines(rows: List[dict]) -> str:
    if not rows:
        return "[No rows found]"
    return "\n".join(json.dumps(row, default=str) for row in rows)


def _cache_key(account_name: str, row_limit_per_table: int) -> tuple[str, int]:
    return account_name.strip().lower(), int(row_limit_per_table)


def _get_cached_response(account_name: str, row_limit_per_table: int) -> str | None:
    key = _cache_key(account_name, row_limit_per_table)
    now = time.time()
    with _BQ_READ_CACHE_LOCK:
        cached = _BQ_READ_CACHE.get(key)
        if not cached:
            return None
        ts, payload = cached
        if now - ts > _CACHE_TTL_SECONDS:
            _BQ_READ_CACHE.pop(key, None)
            return None
        return payload


def _set_cached_response(account_name: str, row_limit_per_table: int, payload: str) -> None:
    key = _cache_key(account_name, row_limit_per_table)
    with _BQ_READ_CACHE_LOCK:
        _BQ_READ_CACHE[key] = (time.time(), payload)


def _query_account_rows(
    client: bigquery.Client,
    table_name: str,
    selected_columns: list[str],
    account_name: str,
    row_limit_per_table: int,
    account_columns: list[str] | None = None,
) -> list[dict]:
    columns_sql = ",\n          ".join(selected_columns)
    candidate_columns: list[str] = []
    for col in (account_columns or ["SF_ACCT_NAME", "customer_name"]):
        normalized = col.strip()
        if normalized and normalized not in candidate_columns:
            candidate_columns.append(normalized)

    if not candidate_columns:
        raise ValueError("account_columns must include at least one column name.")

    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("account_name", "STRING", account_name),
            bigquery.ScalarQueryParameter("row_limit", "INT64", int(row_limit_per_table)),
        ],
        use_cache=False
    )

    last_error: Exception | None = None
    for account_column in candidate_columns:
        query = f"""
            SELECT
              {columns_sql}
            FROM `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{table_name}`
            WHERE LOWER(TRIM({account_column})) = LOWER(TRIM(@account_name))
               OR LOWER(TRIM({account_column})) LIKE CONCAT('%', LOWER(TRIM(@account_name)), '%')
               OR REPLACE(LOWER(TRIM({account_column})), "'", "") = REPLACE(LOWER(TRIM(@account_name)), "'", "")
               OR REPLACE(LOWER(TRIM({account_column})), "'", "") LIKE CONCAT('%', REPLACE(LOWER(TRIM(@account_name)), "'", ""), '%')
            LIMIT @row_limit
            """
        try:
            started_at = time.perf_counter()
            rows = client.query(query, job_config=job_config).result(
                timeout=_BQ_QUERY_TIMEOUT_SECONDS
            )
            row_dicts = [dict(row.items()) for row in rows]
            elapsed = time.perf_counter() - started_at
            logger.info(
                "BQ query ok table=%s account_col=%s account=%s rows=%d elapsed=%.2fs",
                table_name,
                account_column,
                account_name,
                len(row_dicts),
                elapsed,
            )
            return row_dicts
        except Exception as exc:
            # Some tables use a different account-name column. If this one doesn't
            # exist, try the next candidate; otherwise bubble up the real error.
            msg = str(exc).lower()
            logger.warning(
                "BQ query failed table=%s account_col=%s account=%s error=%s",
                table_name,
                account_column,
                account_name,
                exc,
            )
            if "unrecognized name" in msg or "name" in msg and account_column.lower() in msg:
                last_error = exc
                continue
            raise

    if last_error is not None:
        raise last_error
    return []


def read_account_data_from_bq(
    account_name: str,
    row_limit_per_table: int = 500,
    tool_context: ToolContext = None,
) -> str:
    """Read account-filtered records from product_entitlement and product_mapping tables.

    Args:
        account_name: Account name to filter on (SF_ACCT_NAME).
        row_limit_per_table: Maximum rows to return per table.
        tool_context: Auto-injected by ADK. Used to persist the raw payload into
            session state so generate_qbr_ppt can read it directly (slide-7
            coloring) without the LLM re-passing the large blob.

    Returns:
        Concatenated string sections for both tables, similar to read_account_data output.
    """
    if not account_name or not account_name.strip():
        return "ERROR: account_name is required."

    # cached_response = _get_cached_response(account_name, row_limit_per_table)
    # if cached_response is not None:
    #      return cached_response

    try:
        logger.info("Starting BQ read for account=%s row_limit=%d", account_name, int(row_limit_per_table))
        client = bigquery.Client(project=BQ_PROJECT_ID)

        entitlement_query = f"""
        SELECT
          SF_ACCT_ID,
          SF_ACCT_NAME,
          D_CORE_VS_POWER_APPS,
          PRODUCT_GROUP,
          PRODUCT_NAME,
          D_ALERT_STATUS_P2P,
          D_ALERT_STATUS_CONSOLIDATED_EXPENSE,
          CREATED_AT
        FROM `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_TABLE_ENTITLEMENT}`
        WHERE LOWER(TRIM(SF_ACCT_NAME)) = LOWER(TRIM(@account_name))
           OR LOWER(TRIM(SF_ACCT_NAME)) LIKE CONCAT('%', LOWER(TRIM(@account_name)), '%')
           OR REPLACE(REPLACE(LOWER(TRIM(SF_ACCT_NAME)), "'", ""), '\u2019', "") = REPLACE(REPLACE(LOWER(TRIM(@account_name)), "'", ""), '\u2019', "")
           OR REPLACE(REPLACE(LOWER(TRIM(SF_ACCT_NAME)), "'", ""), '\u2019', "") LIKE CONCAT('%', REPLACE(REPLACE(LOWER(TRIM(@account_name)), "'", ""), '\u2019', ""), '%')
        ORDER BY CREATED_AT DESC
        LIMIT @row_limit
        """

        mapping_query = f"""
        SELECT
          SF_ACCT_ID,
          SF_ACCT_NAME,
          SUBSCRIPTION_START_DATE,
          SUBSCRIPTION_END_DATE,
          PRODUCT_GROUP,
          PRODUCT_NAME,
          QUANTITY,
          PRODUCT_HEAT_LEVEL,
          CREATED_AT
        FROM `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_TABLE_MAPPING}`
        WHERE LOWER(TRIM(SF_ACCT_NAME)) = LOWER(TRIM(@account_name))
           OR LOWER(TRIM(SF_ACCT_NAME)) LIKE CONCAT('%', LOWER(TRIM(@account_name)), '%')
           OR REPLACE(REPLACE(LOWER(TRIM(SF_ACCT_NAME)), "'", ""), '\u2019', "") = REPLACE(REPLACE(LOWER(TRIM(@account_name)), "'", ""), '\u2019', "")
           OR REPLACE(REPLACE(LOWER(TRIM(SF_ACCT_NAME)), "'", ""), '\u2019', "") LIKE CONCAT('%', REPLACE(REPLACE(LOWER(TRIM(@account_name)), "'", ""), '\u2019', ""), '%')
        ORDER BY CREATED_AT DESC
        LIMIT @row_limit
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("account_name", "STRING", account_name),
                bigquery.ScalarQueryParameter("row_limit", "INT64", int(row_limit_per_table)),
            ]
        )

        entitlement_job = client.query(entitlement_query, job_config=job_config)
        mapping_job = client.query(mapping_query, job_config=job_config)

        entitlement_rows = [dict(row.items()) for row in entitlement_job.result(timeout=_BQ_QUERY_TIMEOUT_SECONDS)]
        mapping_rows = [dict(row.items()) for row in mapping_job.result(timeout=_BQ_QUERY_TIMEOUT_SECONDS)]

        if not entitlement_rows and not mapping_rows:
            return (
                f"ERROR: No rows found in BigQuery for account '{account_name}'. "
                "Please verify SF_ACCT_NAME in BigQuery tables and retry with exact account_name."
            )

        sections = [
            "\n" + "=" * 60,
            (
                f"SUMMARY: BigQuery read for account '{account_name}' "
                f"from {BQ_PROJECT_ID}.{BQ_DATASET_ID}"
            ),
            "=" * 60 + "\n",
            "\n" + "=" * 60,
            f"TABLE: {BQ_TABLE_ENTITLEMENT}",
            "=" * 60 + "\n",
            _rows_to_json_lines(entitlement_rows),
            "\n" + "=" * 60,
            f"TABLE: {BQ_TABLE_MAPPING}",
            "=" * 60 + "\n",
            _rows_to_json_lines(mapping_rows),
        ]
        response_payload = "\n".join(sections)
        # _set_cached_response(account_name, row_limit_per_table, response_payload)

        # Hand the raw payload to downstream tools via session state so the LLM
        # doesn't have to copy this large blob into generate_qbr_ppt's argument.
        if tool_context is not None:
            try:
                tool_context.state[STATE_KEY_BQ_ACCOUNT_DATA] = response_payload
            except Exception as state_err:  # pragma: no cover - defensive
                logger.warning("Failed to write bq_account_data to session state: %s", state_err)

        logger.info(
            "Completed BQ read for account=%s entitlement_rows=%d mapping_rows=%d",
            account_name,
            len(entitlement_rows),
            len(mapping_rows),
        )
        return response_payload
    except Exception as exc:
        logger.exception("BQ read failed for account=%s", account_name)
        return f"ERROR: BigQuery read failed for account '{account_name}': {exc}"

def read_data_for_summary_from_bq(account_name: str) -> str:
    """Read the account slices needed to build the executive summary."""
    if not account_name or not account_name.strip():
        return "ERROR: account_name is required."

    try:
        client = bigquery.Client(project=BQ_PROJECT_ID)

        product_entitlement_rows = _query_account_rows(
            client=client,
            table_name=BQ_TABLE_ENTITLEMENT,
            selected_columns=[
                "SF_ACCT_NAME",
                "PRODUCT_GROUP",
                "D_ALERT_STATUS_CONSOLIDATED_EXPENSE",
            ],
            account_name=account_name,
            row_limit_per_table=500,
            account_columns=["SF_ACCT_NAME", "customer_name"],
        )

        header_data_rows = _query_account_rows(
            client=client,
            table_name=BQ_TABLE_HEADER,
            selected_columns=["*"],
            account_name=account_name,
            row_limit_per_table=500,
            account_columns=["SF_ACCT_NAME", "customer_name"],
        )

        usage_data_rows = _query_account_rows(
            client=client,
            table_name=BQ_TABLE_USAGE,
            selected_columns=[
                "customer_name",
                "usage_chart_kpi",
            ],
            account_name=account_name,
            row_limit_per_table=500,
            account_columns=["customer_name", "SF_ACCT_NAME"],
        )

        value_snapshot_rows = _query_account_rows(
            client=client,
            table_name=BQ_TABLE_VALUE_SNAPSHOT,
            selected_columns=[
                "customer_name",
                "total_active_contracts",
                "invoice_cycle_time",
                "Requisition_Cycle_Time",
                "total_on_contract_savings",
            ],
            account_name=account_name,
            row_limit_per_table=500,
            account_columns=["customer_name", "SF_ACCT_NAME"],
        )

        sections = [
            "\n" + "=" * 60,
            f"SUMMARY INPUTS FOR EXECUTIVE SUMMARY: {account_name}",
            "=" * 60 + "\n",
            "\n" + "=" * 60,
            f"TABLE: {BQ_TABLE_ENTITLEMENT}",
            "=" * 60 + "\n",
            _rows_to_json_lines(product_entitlement_rows),
            "\n" + "=" * 60,
            f"TABLE: {BQ_TABLE_HEADER}",
            "=" * 60 + "\n",
            _rows_to_json_lines(header_data_rows),
            "\n" + "=" * 60,
            f"TABLE: {BQ_TABLE_USAGE}",
            "=" * 60 + "\n",
            _rows_to_json_lines(usage_data_rows),
            "\n" + "=" * 60,
            f"TABLE: {BQ_TABLE_VALUE_SNAPSHOT}",
            "=" * 60 + "\n",
            _rows_to_json_lines(value_snapshot_rows),
        ]
        return "\n".join(sections)
    except Exception as exc:
        return f"ERROR: BigQuery summary read failed for account '{account_name}': {exc}"

