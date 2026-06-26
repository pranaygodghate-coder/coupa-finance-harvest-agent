"""
Create BigQuery Table for raw data coming from Snowflake.
Creates and loads tables with timestamp.
"""

from google.cloud import bigquery
from dotenv import load_dotenv
import os
import pandas as pd
from datetime import datetime,timezone

load_dotenv()
# Configuration
PROJECT_ID = os.getenv("GCP_PROJECT_ID")
DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE")  
LOCATION = os.getenv("GCP_REGION")  

# Schema for harvest_c360_product_entitlement
PRODUCT_ENTITLEMENT_SCHEMA = [
    bigquery.SchemaField("SF_ACCT_ID", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("SF_ACCT_NAME", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("D_CORE_VS_POWER_APPS", "STRING"),
    bigquery.SchemaField("PRODUCT_GROUP", "STRING"),
    bigquery.SchemaField("PRODUCT_NAME", "STRING"),
    bigquery.SchemaField("D_ALERT_STATUS_P2P", "STRING"),
    bigquery.SchemaField("D_ALERT_STATUS_CONSOLIDATED_EXPENSE", "STRING"),
    bigquery.SchemaField("CREATED_AT","TIMESTAMP")
]

# Schema for harvest_c360_product_mapping
PRODUCT_MAPPING_SCHEMA = [
    bigquery.SchemaField("SF_ACCT_ID", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("SF_ACCT_NAME", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("SUBSCRIPTION_START_DATE", "DATE"),
    bigquery.SchemaField("SUBSCRIPTION_END_DATE", "DATE"),
    bigquery.SchemaField("PRODUCT_GROUP", "STRING"),
    bigquery.SchemaField("PRODUCT_NAME", "STRING"),
    bigquery.SchemaField("QUANTITY", "FLOAT64"),
    bigquery.SchemaField("PRODUCT_HEAT_LEVEL", "STRING"),
    bigquery.SchemaField("CREATED_AT","TIMESTAMP")
]

# Schema for harvest_c360_usage_by_month
USAGE_BY_MONTH_SCHEMA = [
    bigquery.SchemaField("SF_ACCT_ID", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("SF_ACCT_NAME", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("HISTORIC_MONTH", "TIMESTAMP"),
    bigquery.SchemaField("COUNT_USER_HAD_ACTIVITY_IS_ACTIVATED", "FLOAT64"),
    bigquery.SchemaField("COUNT_USERS_THAT_LOGGED_IN", "FLOAT64"),
    bigquery.SchemaField("COUNT_USERS_REQUISITION_CREATED", "FLOAT64"),
    bigquery.SchemaField("COUNT_EXPENSE_USER_HAD_ACTIVITY", "FLOAT64"),
    bigquery.SchemaField("COUNT_USERS_APPROVED", "FLOAT64"),
    bigquery.SchemaField("COUNT_INVENTORY_USER_HAD_ACTIVITY", "FLOAT64"),
    bigquery.SchemaField("COUNT_PURCHASING_USER_HAD_ACTIVITY", "FLOAT64"),
    bigquery.SchemaField("COUNT_SOURCING_USER_HAD_ACTIVITY", "FLOAT64"),
    bigquery.SchemaField("CREATED_AT","TIMESTAMP")
]

# Schema for harvest_c360_header_data
HEADER_DATA_SCHEMA = [
    bigquery.SchemaField("SF_ACCT_ID", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("SF_ACCT_NAME", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("HOSTNAME_EN", "STRING"),
    bigquery.SchemaField("OPEN_RENEWAL_ACV_CONVERTED_TOTAL", "FLOAT64"),
    bigquery.SchemaField("CONTRACT_START_DATE", "DATE"),
    bigquery.SchemaField("CONTRACT_END_DATE", "DATE"),
    bigquery.SchemaField("NEXT_OPEN_RENEWAL_DATE", "DATE"),
    bigquery.SchemaField("CUSTOMER_STATUS", "STRING"),
    bigquery.SchemaField("CVM_CUSTOMER_RATING", "FLOAT64"),
    bigquery.SchemaField("CUSTOMER_HEAT_LEVEL", "STRING"),
    bigquery.SchemaField("COUPA_EXECUTIVE_SPONSOR_NAME", "STRING"),
    bigquery.SchemaField("CVM_OWNER", "STRING"),
    bigquery.SchemaField("ACCOUNT_OWNER", "STRING"),
    bigquery.SchemaField("COUNT_OF_OPEN_CASES", "FLOAT64"),
    bigquery.SchemaField("PROCUREMENT_OMA", "FLOAT64"),
    bigquery.SchemaField("COUPA_INDUSTRY", "STRING"),
    bigquery.SchemaField("CUSTOMER_SUCCESS_PLAN", "STRING"),
    bigquery.SchemaField("LAST_CUSTOMER_CHECKIN", "DATE"),
    bigquery.SchemaField("CREATED_AT", "TIMESTAMP"),
]

# Schema for harvest_c360_license_counts
LICENSE_COUNTS_SCHEMA = [
    bigquery.SchemaField("SF_ACCT_ID", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("SF_ACCT_NAME", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("HOSTNAME_EN", "STRING"),
    bigquery.SchemaField("D_CURRENT_ACTIVE_PRODUCTION_USERS_MI", "FLOAT64"),
    bigquery.SchemaField("D_OMA_ADJUST_PURCHASE", "FLOAT64"),
    bigquery.SchemaField("D_INVENTORY_USERS_SET_TO_MI", "FLOAT64"),
    bigquery.SchemaField("D_PURCHASING_USERS_SET_TO_MI", "FLOAT64"),
    bigquery.SchemaField("D_SOURCING_USERS_SET_TO_MI", "FLOAT64"),
    bigquery.SchemaField("EXPENSE", "FLOAT64"),
    bigquery.SchemaField("D_EXPENSE_USERS_SET_TO_MI", "FLOAT64"),
    bigquery.SchemaField("D_ANALYTICS_USERS_MAX_MI", "FLOAT64"),
    bigquery.SchemaField("D_ANALYTICS_USERS_SET_TO_MI", "FLOAT64"),
    bigquery.SchemaField("CREATED_AT", "TIMESTAMP"),
]

AGENT_MAPPING_SCHEMA = [
    bigquery.SchemaField("Product_Area", "STRING"),
    bigquery.SchemaField("Product", "STRING"),
    bigquery.SchemaField("Agent", "STRING"),
    bigquery.SchemaField("Release", "STRING"),
    bigquery.SchemaField("Status", "STRING"),
    bigquery.SchemaField("Designation", "STRING"),
    bigquery.SchemaField("Description", "STRING"),
    bigquery.SchemaField("CREATED_AT", "TIMESTAMP"),
]

def create_dataset_if_not_exists(client, dataset_id):
    """Create dataset if it doesn't exist."""
    try:
        client.get_dataset(dataset_id)
        print(f"Dataset {dataset_id} already exists")
    except Exception:
        dataset = bigquery.Dataset(dataset_id)
        dataset.location = LOCATION
        client.create_dataset(dataset)
        print(f"Created dataset: {dataset_id}")


def create_table(client, table_id, schema):
    """Create a BigQuery table with the given schema."""
    table = bigquery.Table(table_id, schema=schema)
    table = client.create_table(table, exists_ok=True)
    print(f"Created table: {table.full_table_id}")
    return table


def load_csv_to_table(client, table_id, csv_path, schema):
    # """Load CSV data into BigQuery table."""
    # job_config = bigquery.LoadJobConfig(
    #     schema=schema,
    #     skip_leading_rows=1,
    #     source_format=bigquery.SourceFormat.CSV,
    #     write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    # )
    
    # with open(csv_path, "rb") as f:
    #     job = client.load_table_from_file(f, table_id, job_config=job_config)
    # job.result()
    
    # table = client.get_table(table_id)
    # print(f"Loaded {table.num_rows} rows into {table_id}")
    """Load CSV data into BigQuery table with created_at timestamp."""
        # Read CSV into DataFrame
    df = pd.read_csv(csv_path)
        
        # Convert any timestamp columns to timezone-aware (fixes HISTORIC_MONTH issue)
    for col in df.columns:
        if df[col].dtype == 'object':
            try:
                df[col] = pd.to_datetime(df[col], utc=True, errors='ignore')
            except:
                pass
        
        # Explicitly handle HISTORIC_MONTH if present
    if 'HISTORIC_MONTH' in df.columns:
        df['HISTORIC_MONTH'] = pd.to_datetime(df['HISTORIC_MONTH'], utc=True)
        
        # Add created_at timestamp (non-deprecated way)
    df['CREATED_AT'] = datetime.now(timezone.utc)
        
    job_config = bigquery.LoadJobConfig(
        schema=schema,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    )
        
    job = client.load_table_from_dataframe(df, table_id, job_config=job_config)
    job.result()
        
    table = client.get_table(table_id)
    print(f"Loaded {table.num_rows} rows into {table_id}")

def load_excel_to_table(client, table_id, excel_path):
    # """Load Excel data into BigQuery table using pandas."""
    # # Read Excel file
    # df = pd.read_excel(excel_path)
    
    # # Clean column names (replace spaces with underscores, remove special chars)
    # df.columns = [
    #     col.strip().replace(" ", "_").replace("-", "_").replace("(", "").replace(")", "")
    #     for col in df.columns
    # ]
    
    # # Load to BigQuery
    # job_config = bigquery.LoadJobConfig(
    #     write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    #     autodetect=True,
    # )
    
    # job = client.load_table_from_dataframe(df, table_id, job_config=job_config)
    # job.result()
    
    # table = client.get_table(table_id)
    # print(f"Loaded {table.num_rows} rows into {table_id}")
    # print(f"Columns: {list(df.columns)}")
    """Load Excel data into BigQuery table with created_at timestamp."""
    # Read Excel file
    df = pd.read_excel(excel_path)
    
    # Clean column names (replace spaces with underscores, remove special chars)
    df.columns = [
        col.strip().replace(" ", "_").replace("-", "_").replace("(", "").replace(")", "")
        for col in df.columns
    ]
    
    # Add created_at timestamp
    df['CREATED_AT'] = datetime.utcnow()
    
    # Load to BigQuery
    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        autodetect=True,
    )
    
    job = client.load_table_from_dataframe(df, table_id, job_config=job_config)
    job.result()
    
    table = client.get_table(table_id)
    print(f"Loaded {table.num_rows} rows into {table_id}")
    print(f"Columns: {list(df.columns)}")

def main():
    # Initialize client
    client = bigquery.Client(project=PROJECT_ID)
    
    # Full dataset ID
    dataset_id = f"{PROJECT_ID}.{DATASET_ID}"
    
    # Create dataset
    create_dataset_if_not_exists(client, dataset_id)
    
    #=== Table 1: Product Entitlement (from CSV) ===
    product_table_id = f"{dataset_id}.product_entitlement"
    create_table(client, product_table_id, PRODUCT_ENTITLEMENT_SCHEMA)
    load_csv_to_table(
        client,
        product_table_id,
        "harvest_c360_product_entitlement.csv",
        PRODUCT_ENTITLEMENT_SCHEMA
    )
    
    # === Table 2: Agent Mapping (from Excel) ===
    agent_table_id = f"{dataset_id}.agent_mapping"
    load_excel_to_table(
        client,
        agent_table_id,
        "Agent Mapping.xlsx"
    )
    
        # === Table 3: Product Mapping (from CSV) ===
    product_mapping_table_id = f"{dataset_id}.product_mapping"
    create_table(client, product_mapping_table_id, PRODUCT_MAPPING_SCHEMA)
    load_csv_to_table(
        client,
        product_mapping_table_id,
        "harvest_c360_product_mapping.csv",
        PRODUCT_MAPPING_SCHEMA
    )
    
    # # === Table 4: Usage by Month (from CSV) ===
    usage_table_id = f"{dataset_id}.usage_by_month"
    create_table(client, usage_table_id, USAGE_BY_MONTH_SCHEMA)
    load_csv_to_table(
        client,
        usage_table_id,
        "harvest_c360_usage_by_month.csv",
        USAGE_BY_MONTH_SCHEMA
    )
    
        # === Table 5: Header Data (from CSV) ===
    header_table_id = f"{dataset_id}.header_data"
    create_table(client, header_table_id, HEADER_DATA_SCHEMA)
    load_csv_to_table(
        client,
        header_table_id,
        "harvest_c360_header_data.csv",
        HEADER_DATA_SCHEMA
    )
    
    # === Table 6: License Counts (from CSV) ===
    license_table_id = f"{dataset_id}.license_counts"
    create_table(client, license_table_id, LICENSE_COUNTS_SCHEMA)
    load_csv_to_table(
        client,
        license_table_id,
        "harvest_c360_license_counts.csv",
        LICENSE_COUNTS_SCHEMA
    )
    
    # === Table 7: Coupa Pay Volumes (from Excel) ===
    pay_volumes_table_id = f"{dataset_id}.coupa_pay_volumes"
    load_excel_to_table(
        client,
        pay_volumes_table_id,
        "harvest_coupa_pay_volumes.xlsx"
    )

    print("\n✅ All tables created and loaded successfully!")
    print(f"   - {product_table_id}")
    print(f"   - {agent_table_id}")
    print(f"   - {product_mapping_table_id}")
    print(f"   - {usage_table_id}")
    print(f"   - {header_table_id}")
    print(f"   - {license_table_id}")
    print(f"   - {pay_volumes_table_id}")


if __name__ == "__main__":
    main()