import os
import json
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
from google.cloud import bigquery

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

BASE_DATASET_NAME = "coupa_qbr_data"
BASE_TABLE_NAME = "qbr_dashboard"
COUPA_FINANCE_DATASET_NAME = "coupa_finance"
HERO_TABLE_NAME = "header_data"
USAGE_TABLE_NAME = "usage_data"
VALUE_SNAPSHOT_TABLE_NAME = "value_snapshot"
COUPA_PAY_DERIVED_TABLE_NAME = "coupa_pay_volumes_derived"
PRODUCT_MAPPING_TABLE_NAME = "product_mapping"

SECTION_COLUMNS = {
    "hero": [
        "SF_ACCT_NAME", "company_subtext",
        "CUSTOMER_HEAT_LEVEL", "CVM_CUSTOMER_RATING", "spendsetter_of_the_year_award",
        "OPEN_RENEWAL_ACV_CONVERTED_TOTAL", "CONTRACT_START_DATE", "CONTRACT_END_DATE",
        "prior_acv", "go_live", "primary_erp",
        "implementation_partner", "p2p_active_users_actual",
        "p2p_active_users_licensed", "active_production_users",
        "COUPA_EXECUTIVE_SPONSOR_NAME","CVM_OWNER", "ACCOUNT_OWNER", "LAST_CUSTOMER_CHECKIN",
        "COUNT_OF_OPEN_CASES"
    ],
    "value_snapshot": [
        "po_spend_thru_coupa",
        "invoice_spend_thru_coupa", "total_addressable_spend",
        "coupa_capture_rate_po_pct", "coupa_capture_rate_inv_pct",
        "sourcing_total_sourced_spend", "sourcing_pct_of_po_spend",
        "sourcing_total_projects", "sourcing_total_savings",
        "procurement_spend_under_contract",
        "procurement_pr_to_po_cycle_days",
        "invoicing_processing_cycle_days",
        "invoicing_first_time_match_rate_pct",
        "additional_total_contracts",
        "additional_early_pay_discounts",
        "coupa_pay_spend_ttm", "vcard_volume_ttm",
        "epd_rebates_ttm", "est_rebate_opportunity_low",
        "est_rebate_opportunity_high", "total_value_realized",
        "pay_narrative", "value_decomposition"
    ],
    "usage": [
        "einvoice_pct_previous", "einvoice_pct_current",
        "einvoice_pct_delta_pp", "epo_pct_previous",
        "epo_pct_current", "epo_pct_delta_pp",
        "ftm_pct_previous", "ftm_pct_current",
        "ftm_pct_delta_pp", "invoice_spend_previous",
        "invoice_spend_current", "invoice_spend_delta_pct",
        "usage_chart_kpi", "usage_chart_po_savings",
        "usage_chart_einvoice", "usage_chart_contracts",
        "usage_chart_po_source", "usage_chart_inv_channel"
    ],
    "whitespace": [
        "modules_adopted", "modules_underused",
        "value_opportunities", "portfolio_penetration_pct",
        "whitespace_expansion_sequence",
        "whitespace_insights",
        "whitespace_prioritization_factors"
    ],
    "ubp": [
        "current_acv", "est_p2p_sum", "customer_tier",
        "est_ubp_list_acv", "rpi_yoy_pct",
        "inferred_archetype", "customer_archetype_name",
        "recommended_package", "ubp_pricing_rows",
        "ubp_sales_plays", "ubp_promotions",
        "ubp_objections", "ubp_open_questions",
        "ubp_talk_track"
    ],
    "executive_summary": [
        "strategic_initiatives",
        "summary_left_cards",
        "summary_right_cards"
    ],
    "value_decomposition": [
        "total_value_realized",
        "value_decomposition"
    ]
}

# ─────────────────────────────────────────────────────────────────────────────
# Initialize
# ─────────────────────────────────────────────────────────────────────────────

load_dotenv()
project = os.environ.get("GCP_PROJECT_ID")
if not project:
    raise ValueError("GCP_PROJECT_ID environment variable not set")

client = bigquery.Client(project=project)
app = FastAPI()
# Add this CORS middleware

app.add_middleware(

    CORSMiddleware,

    allow_origins=["*"],  # or specify ["http://localhost:5173"]

    allow_credentials=True,

    allow_methods=["*"],

    allow_headers=["*"],
)


def replace_nulls_with_na(value: Any) -> Any:
    if value is None:
        return "N/A"
    if isinstance(value, list):
        return [replace_nulls_with_na(item) for item in value]
    if isinstance(value, dict):
        return {key: replace_nulls_with_na(item) for key, item in value.items()}
    return value


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_optional_float(value: Any) -> Any:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pct_change(current: float, base: float) -> float:
    if base == 0:
        return 0.0
    return ((current - base) / base) * 100.0


def _to_percent(value: float) -> float:
    return value * 100.0


def _build_value_snapshot_payload(row: dict) -> dict:
    has_derived_data = bool(row.get("has_derived_data"))
    has_p2p = bool(row.get("has_p2p"))
    has_sio = bool(row.get("has_sio"))
    po_spend = _to_optional_float(row.get("po_spend"))
    po_spend_prev = _to_optional_float(row.get("po_spend_feb_2025"))
    invoice_spend = _to_optional_float(row.get("TOTAL_INVOICE_SPENT"))
    invoice_spend_3yr = _to_optional_float(row.get("TOTAL_INVOICE_SPENT_3yrs"))
    total_sourced_spend = _to_optional_float(row.get("Total_Sourced_Spend"))
    total_sourcing_projects = row.get("Total_Sourcing_Projects")
    savings_from_sourcing = _to_optional_float(row.get("savings_from_sourcing"))
    total_on_contract_savings= _to_optional_float(row.get("total_on_contract_savings"))
    contract_lekage = _to_optional_float(row.get("contract_lekage"))
    requisition_cycle_time = _to_optional_float(row.get("Requisition_Cycle_Time"))
    invoice_cycle_time = _to_optional_float(row.get("invoice_cycle_time"))
    first_time_match_rate = _to_optional_float(row.get("First_time_match_rate"))
    first_time_match_rate_3yrs = _to_optional_float(row.get("First_time_match_rate_3YRS"))
    total_active_contracts = row.get("total_active_contracts")
    no_of_supplier_contracts = row.get("no_of_supplier_contracts")
    net_60 = _to_optional_float(row.get("net_60"))
    spend_through_coupa_pay = _to_optional_float(row.get("spend_through_coupa_pay"))
    electronic_invoice_savings = _to_optional_float(row.get("electronic_invoice_savings"))
    benchmark_cycle_time = _to_optional_float(row.get("Benchmark_Cycle_Time"))
    on_contract_pct = _to_optional_float(row.get("on_contract_pct"))
    epd_discount_ttm = _to_optional_float(row.get("EPD_DISCOUNT_VOLUME_USD_TTM"))
    total_vcard_ttm = _to_optional_float(row.get("TOTAL_VCARD_VOLUME_USD_TTM"))
    increase_savings_capture = _to_optional_float(
        row.get("Increase_Savings_Capture_Rate_by_improving_On_Contract_Spend")
    )
    po_processing_efficiency = _to_optional_float(row.get("PO_Processing_Efficiency"))

    increase_savings_capture_sio = increase_savings_capture if has_sio else None
    po_processing_efficiency_sio = po_processing_efficiency if has_sio else None
    increase_savings_capture_core = increase_savings_capture if has_p2p else None
    po_processing_efficiency_core = po_processing_efficiency if has_p2p else None


    sourced_vs_po_pct = (
        (total_sourced_spend / po_spend * 100.0)
        if total_sourced_spend is not None and po_spend not in (None, 0)
        else None
    )
    invoice_spend_3yr_change_pct = (
        _pct_change(invoice_spend, invoice_spend_3yr)
        if invoice_spend is not None and invoice_spend_3yr not in (None, 0)
        else None
    )
    first_time_match_pp = (
        _to_percent(first_time_match_rate - first_time_match_rate_3yrs)
        if first_time_match_rate is not None and first_time_match_rate_3yrs is not None
        else None
    )
    estimated_rebate_min = (total_vcard_ttm * 0.008) if total_vcard_ttm is not None else None
    estimated_rebate_max = (total_vcard_ttm * 0.012) if total_vcard_ttm is not None else None
    reduce_time_and_effort = (
        benchmark_cycle_time - invoice_cycle_time
        if benchmark_cycle_time is not None and invoice_cycle_time is not None
        else None
    )

    early_pay_discounts_captured = epd_discount_ttm if has_derived_data else None
    early_pay_discounts_captured_text = (
        f"net 60 invoice mix={_to_percent(net_60):.2f}%" if has_derived_data else None
    )
    vcard_volume = total_vcard_ttm if has_derived_data else None
    epd_rebates = epd_discount_ttm if has_derived_data else None
    estimated_rebate_opportunity = (
        f"{estimated_rebate_min} - {estimated_rebate_max}" if has_derived_data else None
    )
    estimated_rebate_opportunity_text = "Analyst Estimate" if has_derived_data else None
    generate_rebates_through_card_payments = total_vcard_ttm if has_derived_data else None
    savings_generated_with_early_payment_discounts = epd_discount_ttm if has_derived_data else None

    return {
        "po_spend": po_spend,
        "po_spend_text": f"vs. prev {po_spend_prev}",
        "invoice_spend": invoice_spend,
        "invoice_spend_text": (
            f"{invoice_spend_3yr_change_pct:+.2f}% vs. 3yr ago"
            if invoice_spend_3yr_change_pct is not None
            else None
        ),
        "total_addressable_spend": row.get("Total_Addressable_Spend"),
        "Total_Sourced_Spend": total_sourced_spend,
        "Total_Sourced_Spend_text": (
            f"{sourced_vs_po_pct:.2f}% of po spend" if sourced_vs_po_pct is not None else None
        ),
        "Total_Sourcing_Projects": total_sourcing_projects,
        "Total_Sourcing_Projects_text": f"{savings_from_sourcing} total savings",
        "Spend_Under_Contract_Savings_Capture": total_on_contract_savings,
        "Spend_Under_Contract_Savings_Capture_text": f"{contract_lekage} lekage avoided",
        "PR_to_PO_Cycle_Time": requisition_cycle_time,
        "PR_to_PO_Cycle_Time_text": "needs to be decided",
        "Invoice_Processing_Cycle": invoice_cycle_time,
        "Invoice_Processing_Cycle_text": "needs to be decided",
        "First_Time_Match_Rate": _to_percent(first_time_match_rate) if first_time_match_rate is not None else None,
        "First_Time_Match_Rate_text": (
            f"{first_time_match_pp:+.2f}pp vs 3yr ago" if first_time_match_pp is not None else None
        ),
        "Total_Contracts": total_active_contracts,
        "Total_Contracts_text": f"{no_of_supplier_contracts} contracted suppliers",
        "Early_Pay_Discounts_Captured": early_pay_discounts_captured,
        "Early_Pay_Discounts_Captured_text": early_pay_discounts_captured_text,
        "Spend_Thru_Coupa_Pay": spend_through_coupa_pay,
        "VCard_Volume": vcard_volume,
        "EPD_Rebates": epd_rebates,
        "estimated_rebate_oppurtunity": estimated_rebate_opportunity,
        "estimated_rebate_oppurtunity_text": estimated_rebate_opportunity_text,
        "Generate_Rebates_through_Card_Payments": generate_rebates_through_card_payments,
        "Reduce_Invoice_Processing_Costs": electronic_invoice_savings,
        "Reduce_Time_and_Effort_to_process_invoices": reduce_time_and_effort,
        "Savings_Generated_with_Early_Payment_Discounts": savings_generated_with_early_payment_discounts,
        "Increase_Savings_Capture_Rate_by_improving_On-Contract_Spend_Smart_Intake_and_Orchestration": increase_savings_capture_sio,
        "PO_Processing_Efficiency_smart_intake_and_orchestration": po_processing_efficiency_sio,
        "Increase_Savings_Capture_Rate_by_improving_On-Contract_Spend_Core_Procurement": increase_savings_capture_core,
        "PO_Processing_Efficiency_Core_Procurement": po_processing_efficiency_core,
        "Increase_Spend_On_Contract_Through_More_Sourcing_Activities": "NA",
        "Total_Sourcing_Savings": "NA",
    }


def _build_value_snapshot_query() -> str:
    snapshot_table_ref = f"`{project}.{COUPA_FINANCE_DATASET_NAME}.{VALUE_SNAPSHOT_TABLE_NAME}`"
    coupa_pay_table_ref = f"`{project}.{COUPA_FINANCE_DATASET_NAME}.{COUPA_PAY_DERIVED_TABLE_NAME}`"
    product_mapping_table_ref = f"`{project}.{COUPA_FINANCE_DATASET_NAME}.{PRODUCT_MAPPING_TABLE_NAME}`"
    return f"""
        WITH snapshot_derived AS (
            SELECT
                vs.*,
                (
                    (
                        (SAFE_CAST(vs.po_spend AS FLOAT64) * SAFE_CAST(vs.on_contract_pct AS FLOAT64) - 0.20) * 0.04
                        +
                        (SAFE_CAST(vs.po_spend AS FLOAT64) * SAFE_CAST(vs.Off_Contract_pct AS FLOAT64) - 0.20) * 0.04
                    ) * 0.15
                ) AS Increase_Savings_Capture_Rate_by_improving_On_Contract_Spend,
                SAFE_CAST(vs.Benchmark_Cycle_Time AS FLOAT64) - SAFE_CAST(vs.Requisition_Cycle_Time AS FLOAT64) AS PO_Processing_Efficiency
            FROM {snapshot_table_ref} vs
            WHERE LOWER(vs.customer_name) = LOWER(@customer_name)
            QUALIFY ROW_NUMBER() OVER (PARTITION BY LOWER(vs.customer_name) ORDER BY vs.create_date DESC) = 1
        ),
        coupa_pay_derived AS (
            SELECT
                cd.*
            FROM {coupa_pay_table_ref} cd
            WHERE LOWER(cd.SFDC_NAME) = LOWER(@customer_name)
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY LOWER(cd.SFDC_NAME)
                ORDER BY cd.latest_transaction_month DESC, cd.updated_at DESC
            ) = 1
        ),
        product_flags AS (
            SELECT
                LOWER(TRIM(pm.SF_ACCT_NAME)) AS account_key,
                MAX(CASE WHEN UPPER(TRIM(pm.PRODUCT_GROUP)) = 'P2P' THEN 1 ELSE 0 END) AS has_p2p,
                MAX(CASE WHEN UPPER(TRIM(pm.PRODUCT_NAME)) = 'SIO' THEN 1 ELSE 0 END) AS has_sio
            FROM {product_mapping_table_ref} pm
            GROUP BY LOWER(TRIM(pm.SF_ACCT_NAME))
        ),
        joined AS (
            SELECT
                sd.*,
                (cd.SFDC_NAME IS NOT NULL) AS has_derived_data,
                COALESCE(pf.has_p2p, 0) = 1 AS has_p2p,
                COALESCE(pf.has_sio, 0) = 1 AS has_sio,
                CASE
                    WHEN COALESCE(sd.epd_owned, FALSE) THEN cd.EPD_DISCOUNT_VOLUME_USD_12M
                    ELSE 0
                END AS EPD_DISCOUNT_VOLUME_USD_TTM,
                cd.TOTAL_VCARD_VOLUME_USD_12M AS TOTAL_VCARD_VOLUME_USD_TTM
            FROM snapshot_derived sd
            LEFT JOIN coupa_pay_derived cd
                ON LOWER(sd.customer_name) = LOWER(cd.SFDC_NAME)
            LEFT JOIN product_flags pf
                ON LOWER(TRIM(sd.customer_name)) = pf.account_key
        )
        SELECT * FROM joined
    """

# ─────────────────────────────────────────────────────────────────────────────
# Endpoint
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/section")
async def get_section(
    customer_name: str = Query(..., description="Customer name to query"),
    section: str = Query(..., description="Section name (hero, value_snapshot, usage, whitespace, ubp, executive_summary, value_decomposition)")
) -> JSONResponse:
    """
    Fetch a specific section of the QBR dashboard for a customer.
    
    Args:
        customer_name: The customer name (e.g., "Casey's General Stores Inc.")
        section: The section to retrieve (must be a key in SECTION_COLUMNS)
    
    Returns:
        JSONResponse with the requested section data, or error
    """
    # Validate section
    if section not in SECTION_COLUMNS:
        return JSONResponse(
            status_code=400,
            content={"error": "Invalid section name"}
        )
    
    if section == "value_snapshot":
        value_snapshot_query = _build_value_snapshot_query()
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("customer_name", "STRING", customer_name)
            ]
        )
        rows = list(client.query(value_snapshot_query, job_config=job_config).result())
        if not rows:
            return JSONResponse(
                status_code=404,
                content={"error": "Customer not found"}
            )

        payload = _build_value_snapshot_payload(dict(rows[0].items()))
        payload_serializable = json.loads(json.dumps(payload, default=str))
        payload_normalized = replace_nulls_with_na(payload_serializable)
        return JSONResponse(content=payload_normalized)

    # Build column list and source table.
    columns = SECTION_COLUMNS[section]
    if section == "hero":
        select_columns = [
            "COALESCE(COUNT_OF_OPEN_CASES, 0) AS COUNT_OF_OPEN_CASES" if col == "COUNT_OF_OPEN_CASES" else col
            for col in columns
        ]
        columns_str = ", ".join(select_columns)
        table_ref = f"`{project}.{COUPA_FINANCE_DATASET_NAME}.{HERO_TABLE_NAME}`"
        where_clause = "WHERE TRIM(LOWER(SF_ACCT_NAME)) = TRIM(LOWER(@customer_name))"
    elif section == "usage":
        columns_str = ", ".join(columns)
        table_ref = f"`{project}.{COUPA_FINANCE_DATASET_NAME}.{USAGE_TABLE_NAME}`"
        where_clause = "WHERE customer_name = @customer_name"
    else:
        columns_str = ", ".join(columns)
        table_ref = f"`{project}.{BASE_DATASET_NAME}.{BASE_TABLE_NAME}`"
        where_clause = "WHERE customer_name = @customer_name"

    # Build query with parameterization
    query = f"""
        SELECT {columns_str}
        FROM {table_ref}
        {where_clause}
        LIMIT 1
    """
    
    # Execute query
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("customer_name", "STRING", customer_name)
        ]
    )
    
    rows = list(client.query(query, job_config=job_config).result())
    
    # Handle not found
    if not rows:
        return JSONResponse(
            status_code=404,
            content={"error": "Customer not found"}
        )
    
    # Convert row to dict
    result = dict(rows[0].items())
    
    # Serialize with default=str for dates/timestamps, then deserialize to get clean dict
    result_serializable = json.loads(json.dumps(result, default=str))
    
    # Normalize nulls in scalars and nested structures before returning.
    result_normalized = replace_nulls_with_na(result_serializable)

    # Return JSON response
    return JSONResponse(content=result_normalized)


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
