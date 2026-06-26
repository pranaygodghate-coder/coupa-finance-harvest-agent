"""Executive summary section — strategic initiatives & summary cards from qbr_dashboard."""

from typing import Optional

from . import common

COLUMNS = [
    "strategic_initiatives",
    "summary_left_cards",
    "summary_right_cards",
]


def fetch(customer_name: str) -> Optional[dict]:
    table_ref = common.qbr_table()
    where_clause = "WHERE customer_name = @customer_name"
    return common.fetch_columns(COLUMNS, table_ref, where_clause, customer_name)
