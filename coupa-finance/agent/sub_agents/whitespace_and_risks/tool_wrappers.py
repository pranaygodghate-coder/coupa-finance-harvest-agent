"""
Whitespace & Risks Tools
========================
Wrapper tools that transform whitespace analysis JSON to dashboard format
before passing to parent tools.
"""
import json

# Import existing tools from parent tools folder
from tools.file_reader import list_available_accounts, read_account_data
from tools.html_generator import (
    store_dashboard_json as _parent_store,
    generate_html_dashboard as _parent_generate,
    _repair_json,
)


def store_whitespace_json(json_str: str) -> str:
    """
    Stores the whitespace analysis JSON, transforming to dashboard format.
    
    Args:
        json_str: JSON string with whitespace format (metadata + sections)
                  OR standard dashboard format (hero + whitespace)
    
    Returns:
        str: 8-char key for generate_html_dashboard, or error message.
    """
    try:
        # Parse JSON
        try:
            payload = json.loads(json_str)
        except json.JSONDecodeError:
            payload = json.loads(_repair_json(json_str))
        
        # Transform if whitespace agent format (has "prioritizationFactors" at root)
        if "prioritizationFactors" in payload or "expansionSequence" in payload or "insights" in payload:
            payload = transform_to_dashboard_format(payload)
        
        # Pass transformed JSON to parent
        return _parent_store(json.dumps(payload))
    except Exception as e:
        return f"ERROR: {str(e)}"


def generate_html_dashboard(payload_key: str) -> str:
    """Generate HTML dashboard from stored JSON key."""
    return _parent_generate(payload_key)


def transform_to_dashboard_format(payload: dict) -> dict:
    """
    Transform whitespace analysis JSON to CVR dashboard format.
    If payload already has 'hero' and 'whitespace', returns as-is.
    """
    if "hero" in payload and "whitespace" in payload:
        return payload
    
    metadata = payload.get("metadata", {})
    company_name = metadata.get("companyName", "Client")
    
    # Build dashboard format
    dashboard = {
        "hero": {
            "companyName": company_name,
            "subtext": "Whitespace & Risks Analysis",
            "tags": [],
            "metaGrid": [
                {"label": "Generated", "value": (metadata.get("generatedAt", "") or "")[:10]},
                {"label": "Analysis", "value": "Whitespace & Risks"}
            ]
        },
        "whitespace": {
            "prioritizationFactors": payload.get("prioritizationFactors", []),
            "expansionSequenceTitle": f"APPLIED TO {company_name.upper()} — RANKED EXPANSION SEQUENCE",
            "expansionSequence": payload.get("expansionSequence", []),
            "landscapeColumns": payload.get("landscapeColumns", []),
            "platformCells": payload.get("platformCells", []),
            "portfolioSummary": payload.get("portfolioSummary", []),
            "insights": payload.get("insights", [])
        },
        "footer": {
            "sources": ", ".join(metadata.get("dataSources", [])) if metadata.get("dataSources") else "Account materials",
            "teamInfo": f"Generated: {metadata.get('generatedAt', '')}"
        }
    }
    
    return dashboard


# Export tools - only file reading tools for JSON-only output
WHITESPACE_RISKS_TOOLS = [
    list_available_accounts,
    read_account_data,
]
