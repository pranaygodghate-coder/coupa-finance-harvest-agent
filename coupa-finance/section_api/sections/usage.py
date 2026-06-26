"""Usage section — adoption / e-invoice / FTM trend columns from usage_data."""

from typing import Optional

from . import common

COLUMNS = [
    "einvoice_pct_previous", "einvoice_pct_current",
    "einvoice_pct_delta_pp", "epo_pct_previous",
    "epo_pct_current", "epo_pct_delta_pp",
    "ftm_pct_previous", "ftm_pct_current",
    "ftm_pct_delta_pp", "invoice_spend_previous",
    "invoice_spend_current", "invoice_spend_delta_pct",
    "usage_chart_kpi", "usage_chart_po_savings",
    "usage_chart_einvoice", "usage_chart_contracts",
    "usage_chart_po_source", "usage_chart_inv_channel",
]


def fetch(customer_name: str) -> Optional[dict]:
    table_ref = common.coupa_finance_table(common.USAGE_TABLE_NAME)
    where_clause = "WHERE customer_name = @customer_name"
    return common.fetch_columns(COLUMNS, table_ref, where_clause, customer_name)
