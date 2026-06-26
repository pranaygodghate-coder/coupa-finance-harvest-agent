"""Value snapshot section.

The most involved section: a derived CTE query joins value_snapshot with the
Coupa-Pay derived volumes and product-mapping flags, then a payload builder turns
the raw row into the dashboard's value-snapshot card model. Kept entirely in this
module so section_api.py carries no SQL.
"""

from typing import Optional

from . import common


def _build_query() -> str:
    snapshot_table_ref = common.coupa_finance_table(common.VALUE_SNAPSHOT_TABLE_NAME)
    coupa_pay_table_ref = common.coupa_finance_table(common.COUPA_PAY_DERIVED_TABLE_NAME)
    product_mapping_table_ref = common.coupa_finance_table(common.PRODUCT_MAPPING_TABLE_NAME)
    return f"""
        WITH snapshot_derived AS (
            SELECT
                vs.*,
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
                MAX(CASE WHEN UPPER(TRIM(pm.PRODUCT_NAME)) = 'P2P (PROCUREMENT + INVOICING)' THEN 1 ELSE 0 END) AS has_p2p,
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


def _build_payload(row: dict) -> dict:
    has_derived_data = bool(row.get("has_derived_data"))
    has_p2p = bool(row.get("has_p2p"))
    has_sio = bool(row.get("has_sio"))
    po_spend = common.to_optional_float(row.get("po_spend"))
    po_spend_prev = common.to_optional_float(row.get("po_spend_feb_2025"))
    invoice_spend = common.to_optional_float(row.get("TOTAL_INVOICE_SPENT"))
    invoice_spend_3yr = common.to_optional_float(row.get("TOTAL_INVOICE_SPENT_3yrs"))
    total_sourced_spend = common.to_optional_float(row.get("Total_Sourced_Spend"))
    total_sourcing_projects = row.get("Total_Sourcing_Projects")
    savings_from_sourcing = common.to_optional_float(row.get("savings_from_sourcing"))
    total_on_contract_savings = common.to_optional_float(row.get("total_on_contract_savings"))
    contract_lekage = common.to_optional_float(row.get("contract_lekage"))
    requisition_cycle_time = common.to_optional_float(row.get("Requisition_Cycle_Time"))
    invoice_cycle_time = common.to_optional_float(row.get("invoice_cycle_time"))
    first_time_match_rate = common.to_optional_float(row.get("First_time_match_rate"))
    first_time_match_rate_3yrs = common.to_optional_float(row.get("First_time_match_rate_3YRS"))
    total_active_contracts = row.get("total_active_contracts")
    no_of_supplier_contracts = row.get("no_of_supplier_contracts")
    net_60 = common.to_optional_float(row.get("net_60"))
    spend_through_coupa_pay = common.to_optional_float(row.get("spend_through_coupa_pay"))
    electronic_invoice_savings = common.to_optional_float(row.get("electronic_invoice_savings"))
    benchmark_cycle_time = common.to_optional_float(row.get("Benchmark_Cycle_Time"))
    epd_discount_ttm = common.to_optional_float(row.get("EPD_DISCOUNT_VOLUME_USD_TTM"))
    total_vcard_ttm = common.to_optional_float(row.get("TOTAL_VCARD_VOLUME_USD_TTM"))
    # On/Off-contract are stored as whole-number percentages (e.g. 9.98 = 9.98%),
    # so divide by 100 to get the multiplier used in the savings formula:
    #   ((po_spend*on% - 0.20)*0.04 + (po_spend*off% - 0.20)*0.04) * 0.15
    # If po_spend or either percentage is missing the result is None, which
    # normalize() renders as "N/A" (e.g. Tyson Foods, whose on_contract is null).
    on_contract_pct = common.to_optional_float(row.get("on_contract_pct"))
    off_contract_pct = common.to_optional_float(row.get("Off_Contract_pct"))
    if po_spend is not None and on_contract_pct is not None and off_contract_pct is not None:
        increase_savings_capture = (
            (
                (po_spend * (on_contract_pct / 100.0) - 0.20) * 0.04
                + (po_spend * (off_contract_pct / 100.0) - 0.20) * 0.04
            )
            * 0.15
        )
    else:
        increase_savings_capture = None
    po_processing_efficiency = common.to_optional_float(row.get("PO_Processing_Efficiency"))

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
        common.pct_change(invoice_spend, invoice_spend_3yr)
        if invoice_spend is not None and invoice_spend_3yr not in (None, 0)
        else None
    )
    first_time_match_pp = (
        common.to_percent(first_time_match_rate - first_time_match_rate_3yrs)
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
        f"net 60 invoice mix={common.to_percent(net_60):.2f}%" if has_derived_data else None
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
        "First_Time_Match_Rate": common.to_percent(first_time_match_rate) if first_time_match_rate is not None else None,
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


def fetch(customer_name: str) -> Optional[dict]:
    row = common.run_single_row(_build_query(), customer_name)
    if row is None:
        return None
    return common.normalize(_build_payload(row))
