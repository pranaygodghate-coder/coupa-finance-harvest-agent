"""
Create the agent_run_metrics BigQuery table (REMOVABLE METRICS)
==============================================================
One-row-per-run metrics table used to compare agent approaches
(approach="agent_engine_v2" vs approach="section_api").

Run once:
    python create_agent_metrics_table.py

It is idempotent (exists_ok=True). To remove the whole feature later, drop the
table and unset METRICS_LOGGING; no application code depends on it existing.
"""

import os

from dotenv import load_dotenv
from google.cloud import bigquery

load_dotenv()

PROJECT = os.getenv("GCP_PROJECT_IDs")
DATASET = os.getenv("METRICS_DATASET")
TABLE = os.getenv("METRICS_TABLE")
TABLE_ID = os.getenv("METRICS_TABLE_ID", f"{PROJECT}.{DATASET}.{TABLE}")

SCHEMA = [
    bigquery.SchemaField("run_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("session_id", "STRING", mode="NULLABLE"),
    bigquery.SchemaField("approach", "STRING", mode="NULLABLE"),
    bigquery.SchemaField("prompt", "STRING", mode="NULLABLE"),
    bigquery.SchemaField("created_at", "TIMESTAMP", mode="NULLABLE"),
    bigquery.SchemaField("num_turns", "INTEGER", mode="NULLABLE"),
    bigquery.SchemaField("total_input_tokens", "INTEGER", mode="NULLABLE"),
    bigquery.SchemaField("total_output_tokens", "INTEGER", mode="NULLABLE"),
    bigquery.SchemaField("total_time_seconds", "FLOAT", mode="NULLABLE"),
    bigquery.SchemaField("success", "BOOLEAN", mode="NULLABLE"),
    bigquery.SchemaField(
        "turns",
        "RECORD",
        mode="REPEATED",
        fields=[
            bigquery.SchemaField("turn_index", "INTEGER", mode="NULLABLE"),
            bigquery.SchemaField("author", "STRING", mode="NULLABLE"),
            bigquery.SchemaField("input_tokens", "INTEGER", mode="NULLABLE"),
            bigquery.SchemaField("output_tokens", "INTEGER", mode="NULLABLE"),
            bigquery.SchemaField("turn_seconds", "FLOAT", mode="NULLABLE"),
        ],
    ),
]


def main() -> None:
    client = bigquery.Client(project=PROJECT)
    table = bigquery.Table(TABLE_ID, schema=SCHEMA)
    created = client.create_table(table, exists_ok=True)
    print(f"Table ready: {created.project}.{created.dataset_id}.{created.table_id}")


if __name__ == "__main__":
    main()
