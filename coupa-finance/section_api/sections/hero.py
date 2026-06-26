"""Hero / header section — account identity & headline metrics from header_data."""

from typing import Optional

from . import common

COLUMNS = [
    "SF_ACCT_NAME", "company_subtext",
    "CUSTOMER_HEAT_LEVEL", "CVM_CUSTOMER_RATING", "spendsetter_of_the_year_award",
    "OPEN_RENEWAL_ACV_CONVERTED_TOTAL", "CONTRACT_START_DATE", "CONTRACT_END_DATE",
    "prior_acv", "go_live", "primary_erp",
    "implementation_partner", "p2p_active_users_actual",
    "p2p_active_users_licensed", "active_production_users",
    "COUPA_EXECUTIVE_SPONSOR_NAME", "CVM_OWNER", "ACCOUNT_OWNER", "LAST_CUSTOMER_CHECKIN",
    "COUNT_OF_OPEN_CASES",
]


def fetch(customer_name: str) -> Optional[dict]:
    select_columns = [
        "COALESCE(COUNT_OF_OPEN_CASES, 0) AS COUNT_OF_OPEN_CASES" if col == "COUNT_OF_OPEN_CASES" else col
        for col in COLUMNS
    ]
    table_ref = common.coupa_finance_table(common.HERO_TABLE_NAME)
    where_clause = "WHERE TRIM(LOWER(SF_ACCT_NAME)) = TRIM(LOWER(@customer_name))"
    return common.fetch_columns(select_columns, table_ref, where_clause, customer_name)
