"""Value decomposition section — total value realized breakdown from qbr_dashboard."""

from typing import Optional

from . import common

COLUMNS = [
    "total_value_realized",
    "value_decomposition",
]


def fetch(customer_name: str) -> Optional[dict]:
    table_ref = common.qbr_table()
    where_clause = "WHERE customer_name = @customer_name"
    return common.fetch_columns(COLUMNS, table_ref, where_clause, customer_name)
