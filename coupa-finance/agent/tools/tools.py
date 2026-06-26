from .html_generator import generate_html_dashboard, store_dashboard_json, extract_vr_fields
from .ppt_generator import generate_qbr_ppt
from .file_reader import list_available_accounts, read_account_data

# Root Agent doesn't need to generate files, it just routes the conversation
ROOT_AGENT_TOOLS = []

# The CVR Analyst Agent gets the file reader AND the generation tools
CVR_ANALYST_TOOLS = [
    list_available_accounts,
    read_account_data,
    extract_vr_fields,
    store_dashboard_json,
    generate_html_dashboard,
    generate_qbr_ppt,
]