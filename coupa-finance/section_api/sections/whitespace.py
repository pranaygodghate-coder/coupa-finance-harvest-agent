"""Whitespace section — module adoption / expansion columns from qbr_dashboard."""

from typing import Optional

from . import common

COLUMNS = [
    "modules_adopted", "modules_underused",
    "value_opportunities", "portfolio_penetration_pct",
    "whitespace_expansion_sequence",
    "whitespace_insights",
    "whitespace_prioritization_factors",
]


def fetch(customer_name: str) -> Optional[dict]:
    table_ref = common.qbr_table()
    where_clause = "WHERE customer_name = @customer_name"
    return common.fetch_columns(COLUMNS, table_ref, where_clause, customer_name)
