"""
Action Plan Tools
=================
Wrapper tools that transform action plan JSON to dashboard format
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


def store_action_plan_json(json_str: str) -> str:
    """
    Stores the action plan JSON, transforming to dashboard format.
    
    Args:
        json_str: JSON string with action plan format (metadata + actions)
                  OR standard dashboard format (hero + actionPlan)
    
    Returns:
        str: 8-char key for generate_html_dashboard, or error message.
    """
    try:
        # Parse JSON
        try:
            payload = json.loads(json_str)
        except json.JSONDecodeError:
            payload = json.loads(_repair_json(json_str))
        
        # Transform if action plan format (has "actions" at root)
        if "actions" in payload and "metadata" in payload:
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
    Transform action plan JSON to CVR dashboard format.
    If payload already has 'hero' and 'actionPlan', returns as-is.
    """
    if "hero" in payload and "actionPlan" in payload:
        return payload
    
    metadata = payload.get("metadata", {})
    actions = payload.get("actions", [])
    
    # Build dashboard format
    dashboard = {
        "hero": {
            "companyName": metadata.get("companyName", "Client"),
            "subtext": "Action Plan",
            "tags": [],
            "metaGrid": [
                {"label": "Generated", "value": (metadata.get("generatedAt", "") or "")[:10]},
                {"label": "Actions", "value": f"{len(actions)} items"}
            ]
        },
        "actionPlan": {
            "actions": actions
        },
        "footer": {
            "sources": ", ".join(set(a.get("source", "") for a in actions if a.get("source"))),
            "teamInfo": f"Generated: {metadata.get('generatedAt', '')}"
        }
    }
    
    return dashboard


# Export tools - only file reading tools for JSON-only output
ACTION_PLAN_TOOLS = [
    list_available_accounts,
    read_account_data,
]
