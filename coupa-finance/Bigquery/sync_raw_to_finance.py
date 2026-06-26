"""
Data Pipeline: Sync from coupa_finance_raw to coupa_finance
Uses MERGE pattern for incremental updates based on CREATED_AT timestamp.
"""

from google.cloud import bigquery
from datetime import datetime, timezone
import time
from dotenv import load_dotenv
import os

load_dotenv()

# Configuration
PROJECT_ID = os.getenv("GCP_PROJECT_ID")
SOURCE_DATASET = os.getenv("DATASET_ID_COUPA_FINANCE_RAW")
TARGET_DATASET = os.getenv("DATASET_ID_COUPA_FINANCE")
LOCATION = os.getenv("GCP_REGION")

# Table configurations: table_name -> (primary_key_columns, all_columns_except_pk)
TABLE_CONFIGS = {
    "product_entitlement": {
        "primary_keys": ["SF_ACCT_ID", "PRODUCT_NAME"],
        "columns": ["SF_ACCT_NAME", "D_CORE_VS_POWER_APPS", "PRODUCT_GROUP", 
                    "D_ALERT_STATUS_P2P", "D_ALERT_STATUS_CONSOLIDATED_EXPENSE", "CREATED_AT"]
    },
    "product_mapping": {
    "primary_keys": ["SF_ACCT_ID", "PRODUCT_NAME", "SUBSCRIPTION_START_DATE"],  # Added SUBSCRIPTION_START_DATE
    "columns": ["SF_ACCT_NAME", "SUBSCRIPTION_END_DATE",
                "PRODUCT_GROUP", "QUANTITY", "PRODUCT_HEAT_LEVEL", "CREATED_AT"]
    },
    "usage_by_month": {
        "primary_keys": ["SF_ACCT_ID", "HISTORIC_MONTH"],
        "columns": ["SF_ACCT_NAME", "COUNT_USER_HAD_ACTIVITY_IS_ACTIVATED", 
                    "COUNT_USERS_THAT_LOGGED_IN", "COUNT_USERS_REQUISITION_CREATED",
                    "COUNT_EXPENSE_USER_HAD_ACTIVITY", "COUNT_USERS_APPROVED",
                    "COUNT_INVENTORY_USER_HAD_ACTIVITY", "COUNT_PURCHASING_USER_HAD_ACTIVITY",
                    "COUNT_SOURCING_USER_HAD_ACTIVITY", "CREATED_AT"]
    },
    "agent_mapping": {
        "primary_keys": ["Product_Area", "Product", "Agent"],
        "columns": ["Release", "Status", "Designation", "Description", "CREATED_AT"]
    },
    "header_data": {
        "primary_keys": ["SF_ACCT_ID"],
        "columns": ["SF_ACCT_NAME", "HOSTNAME_EN", "OPEN_RENEWAL_ACV_CONVERTED_TOTAL",
                    "CONTRACT_START_DATE", "CONTRACT_END_DATE", "NEXT_OPEN_RENEWAL_DATE",
                    "CUSTOMER_STATUS", "CVM_CUSTOMER_RATING", "CUSTOMER_HEAT_LEVEL",
                    "COUPA_EXECUTIVE_SPONSOR_NAME", "CVM_OWNER", "ACCOUNT_OWNER",
                    "COUNT_OF_OPEN_CASES", "PROCUREMENT_OMA", "COUPA_INDUSTRY",
                    "CUSTOMER_SUCCESS_PLAN", "LAST_CUSTOMER_CHECKIN", "CREATED_AT"]
    },
    "license_counts": {
        "primary_keys": ["SF_ACCT_ID"],
        "columns": ["SF_ACCT_NAME", "HOSTNAME_EN", "D_CURRENT_ACTIVE_PRODUCTION_USERS_MI",
                    "D_OMA_ADJUST_PURCHASE", "D_INVENTORY_USERS_SET_TO_MI",
                    "D_PURCHASING_USERS_SET_TO_MI", "D_SOURCING_USERS_SET_TO_MI",
                    "EXPENSE", "D_EXPENSE_USERS_SET_TO_MI", "D_ANALYTICS_USERS_MAX_MI",
                    "D_ANALYTICS_USERS_SET_TO_MI", "CREATED_AT"]
    },
    "coupa_pay_volumes": {
        "primary_keys": ["SFDC_NAME", "TRANSACTION_MONTH"],
        "columns": [
            "VCARD_ON_INVOICE_VOLUME_USD",
            "VCARD_ON_PO_VOLUME_USD", 
            "TOTAL_VCARD_VOLUME_USD",
            "EPD_INVOICE_VOLUME_USD",
            "EPD_DISCOUNT_VOLUME_USD",
            "CREATED_AT"
        ]
    },
}


def create_metadata_table(client):
    """Create load_history metadata table if not exists."""
    table_id = f"{PROJECT_ID}.{METADATA_DATASET}.load_history"
    
    # Check if table already exists
    try:
        client.get_table(table_id)
        print(f"✓ Metadata table ready: {table_id}")
        return  # Table exists, no delay needed
    except Exception:
        pass
    
    # Create new table
    schema = [
        bigquery.SchemaField("table_name", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("load_timestamp", "TIMESTAMP", mode="REQUIRED"),
        bigquery.SchemaField("status", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("rows_inserted", "INT64"),
        bigquery.SchemaField("rows_updated", "INT64"),
        bigquery.SchemaField("error_message", "STRING"),
    ]
    
    table = bigquery.Table(table_id, schema=schema)
    client.create_table(table)
    print(f"✓ Created metadata table: {table_id}")
    
    # Wait for table to propagate
    print("  Waiting for table propagation...")
    time.sleep(5)


def table_exists(client, dataset_id, table_name):
    """Check if a table exists in the dataset."""
    try:
        client.get_table(f"{PROJECT_ID}.{dataset_id}.{table_name}")
        return True
    except Exception:
        return False


def copy_table_if_not_exists(client, table_name):
    """Copy table from source to target if target doesn't exist."""
    source_table = f"{PROJECT_ID}.{SOURCE_DATASET}.{table_name}"
    target_table = f"{PROJECT_ID}.{TARGET_DATASET}.{table_name}"
    
    if not table_exists(client, TARGET_DATASET, table_name):
        print(f"  Target table {table_name} doesn't exist. Creating from source...")
        
        # Check if source exists
        if not table_exists(client, SOURCE_DATASET, table_name):
            print(f"  ⚠ Source table {table_name} doesn't exist. Skipping.")
            return False
        
        # Copy table
        job_config = bigquery.CopyJobConfig(write_disposition="WRITE_TRUNCATE")
        job = client.copy_table(source_table, target_table, job_config=job_config)
        job.result()
        print(f"  ✓ Created target table from source: {target_table}")
        return True
    return False


def generate_merge_sql(table_name, config):
    """Generate MERGE SQL for a table."""
    primary_keys = config["primary_keys"]
    columns = config["columns"]
    all_columns = primary_keys + columns
    
    source_table = f"`{PROJECT_ID}.{SOURCE_DATASET}.{table_name}`"
    target_table = f"`{PROJECT_ID}.{TARGET_DATASET}.{table_name}`"
    metadata_table = f"`{PROJECT_ID}.{METADATA_DATASET}.load_history`"
    
    # Build ON clause for primary key matching
    on_clause = " AND ".join([f"target.{pk} = source.{pk}" for pk in primary_keys])
    
    # Build UPDATE SET clause (exclude primary keys)
    update_set = ",\n    ".join([f"{col} = source.{col}" for col in columns])
    
    # Build INSERT columns and values
    insert_cols = ", ".join(all_columns)
    insert_vals = ", ".join([f"source.{col}" for col in all_columns])
    
    # Partition keys for deduplication
    partition_keys = ", ".join(primary_keys)
    
    sql = f"""
-- Incremental load for {table_name}
DECLARE last_load_timestamp TIMESTAMP;
DECLARE rows_affected INT64;

-- Get the timestamp of the last successful load (default to very old date if none)
SET last_load_timestamp = COALESCE(
  (SELECT MAX(load_timestamp)
   FROM {metadata_table}
   WHERE table_name = '{table_name}' AND status = 'success'),
  TIMESTAMP('1970-01-01')
);

MERGE {target_table} AS target
USING (
  -- Source: deduplicated records modified since last load (keep latest per key)
  SELECT * EXCEPT(rn)
  FROM (
    SELECT *,
           ROW_NUMBER() OVER (PARTITION BY {partition_keys} ORDER BY CREATED_AT DESC) as rn
    FROM {source_table}
    WHERE CREATED_AT > last_load_timestamp
  )
  WHERE rn = 1
) AS source
ON {on_clause}

WHEN MATCHED AND source.CREATED_AT > target.CREATED_AT THEN
  UPDATE SET
    {update_set}

WHEN NOT MATCHED THEN
  INSERT ({insert_cols})
  VALUES ({insert_vals});

-- Capture rows affected
SET rows_affected = @@row_count;

-- Return the count
SELECT rows_affected;
"""
    return sql

def log_load_status(client, table_name, status, rows_inserted=None, rows_updated=None, error_message=None):
    """Log the load status to metadata table."""
    table_id = f"{PROJECT_ID}.{METADATA_DATASET}.load_history"
    
    rows = [{
        "table_name": table_name,
        "load_timestamp": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "rows_inserted": rows_inserted,
        "rows_updated": rows_updated,
        "error_message": error_message,
    }]
    
    errors = client.insert_rows_json(table_id, rows)
    if errors:
        print(f"  ⚠ Failed to log status: {errors}")


def run_merge_for_table(client, table_name, config):
    """Run MERGE operation for a single table."""
    print(f"\n{'='*50}")
    print(f"Processing: {table_name}")
    print(f"{'='*50}")
    
    # Check if source table exists
    if not table_exists(client, SOURCE_DATASET, table_name):
        print(f"  ⚠ Source table doesn't exist in {SOURCE_DATASET}. Skipping.")
        return
    
    # Copy table if target doesn't exist
    was_created = copy_table_if_not_exists(client, table_name)
    
    if was_created:
        # Table was just created, log success and skip merge
        log_load_status(client, table_name, "success", rows_inserted=None, rows_updated=None)
        print(f"  ✓ Initial load complete (full table copy)")
        return
    
    # Generate and run MERGE
    merge_sql = generate_merge_sql(table_name, config)
    print(f"  Running MERGE...")
    
    try:
        query_job = client.query(merge_sql)
        results = list(query_job.result())
        
        # Get rows affected from the SELECT result
        num_rows_affected = results[0][0] if results else 0
        
        log_load_status(client, table_name, "success", 
                       rows_inserted=num_rows_affected, rows_updated=num_rows_affected)
        print(f"  ✓ MERGE complete. Rows affected: {num_rows_affected}")
        
    except Exception as e:
        error_msg = str(e)
        log_load_status(client, table_name, "failed", error_message=error_msg)
        print(f"  ✗ MERGE failed: {error_msg}")


def create_target_dataset(client):
    """Create target dataset if not exists."""
    dataset_id = f"{PROJECT_ID}.{TARGET_DATASET}"
    try:
        client.get_dataset(dataset_id)
        print(f"✓ Target dataset exists: {dataset_id}")
    except Exception:
        dataset = bigquery.Dataset(dataset_id)
        dataset.location = LOCATION
        client.create_dataset(dataset)
        print(f"✓ Created target dataset: {dataset_id}")


def main():
    print("=" * 60)
    print("DATA PIPELINE: coupa_finance_raw → coupa_finance")
    print(f"Started at: {datetime.now(timezone.utc)}")
    print("=" * 60)
    
    # Initialize client
    client = bigquery.Client(project=PROJECT_ID)
    
    # Setup
    create_target_dataset(client)
    create_metadata_table(client)
    
    # Process each table
    for table_name, config in TABLE_CONFIGS.items():
        run_merge_for_table(client, table_name, config)
    
    print("\n" + "=" * 60)
    print("✅ PIPELINE COMPLETE")
    print(f"Finished at: {datetime.now(timezone.utc)}")
    print("=" * 60)


if __name__ == "__main__":
    main()