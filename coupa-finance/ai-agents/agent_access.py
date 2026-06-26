"""
Agent Accessibility Checker for Coupa Finance
Queries BigQuery to determine which AI agents a customer can access based on their product entitlements.
"""

from google.cloud import bigquery
from dotenv import load_dotenv
import os
import json
load_dotenv()
# Configuration
PROJECT_ID = os.getenv("GCP_PROJECT_ID")
DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE")  # Dataset containing product entitlements and agent mapping

# Product entitlement (PRODUCT_NAME) to agent_mapping (Product) mapping
_ENTITLEMENT_TO_PRODUCT: dict[str, list[str]] = {
    "SOURCING":                    ["Sourcing"],
    "CSO":                         ["Sourcing Optimization", "Category Strategy (Cirrus)"],
    "CATEGORY_PLANNER":            ["Category Strategy (Cirrus)", "SC App Studio"],
    "CLM_ADJ":                     ["CLM Standard"],
    "CLMA":                        ["CLM Advanced", "Contract Intelligence", "Contract Analysis"],
    "ANALYTICS_ADJ":               ["Advanced Analytics"],
    "AIC":                         ["Advanced Analytics"],
    "COUPA_PAY":                   ["Digital Payments"],
    "PAY - PAYMENTS":              ["Digital Payments"],
    "PAY - VIRTUAL CARDS":         ["Digital Payments"],
    "PAY - EARLY PAYMENT DISCOUNTS": ["Digital Payments"],
    "QUANTITY_EXPENSE":            ["Expenses"],
    "RPM_ADJ":                     ["Supplier Information Mgmt"],
    "RPMA":                        ["Risk & Performance Mgmt", "Risk & Perf. Mgmt Adv.", "Risk & Exposure Mgmt"],
    "OMA_ADJUST_PURCHASE":         ["Procurement"],
    "COUPA_NAVI_AI_AGENT":         ["Coupa AI & Navi"],
    "PO_COLLABORATION":            ["PO Collaboration"],
    "FORECAST_COLLABORATION":      ["Inventory Collaboration"],
    "INTAKE":                      ["Platform"],
    "INVENTORY":                   ["Inventory Management"],
    "CCW":                         ["Services Procurement"],
    "SERVICES_MAESTRO":            ["Services Procurement"],
    "SPEND_GUARD":                 ["Coupa AI & Navi"],
}


def get_client_agent_access(client_name: str) -> dict:
    """
    Get all AI agents for a given client, showing which are accessible vs require SKU.
    
    Args:
        client_name: The SF_ACCT_NAME to search for (e.g., "Casey's General Stores Inc.")
    
    Returns:
        dict: JSON structure with all agents and their accessibility status
    """
    client = bigquery.Client(project=PROJECT_ID)
    
    # Step 1: Query ALL product entitlements for this client (owned + not owned)
    entitlement_query = f"""
    SELECT 
        SF_ACCT_ID,
        SF_ACCT_NAME,
        PRODUCT_GROUP,
        PRODUCT_NAME,
        D_ALERT_STATUS_P2P,
        D_ALERT_STATUS_CONSOLIDATED_EXPENSE
    FROM `{PROJECT_ID}.{DATASET_ID}.product_entitlement`
    WHERE LOWER(SF_ACCT_NAME) LIKE LOWER(@client_name)
    """
    
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("client_name", "STRING", f"%{client_name}%")
        ]
    )
    
    entitlement_results = client.query(entitlement_query, job_config=job_config).result()
    
    # Step 2: Track ALL entitlements with their ownership status
    all_entitlements = {}  # {PRODUCT_NAME: status}
    owned_products = set()  # Products that are "Owned & Enabled"
    not_owned_products = set()  # Products that are NOT owned
    client_full_name = None
    
    for row in entitlement_results:
        if client_full_name is None:
            client_full_name = row.SF_ACCT_NAME
        
        product_name = row.PRODUCT_NAME
        p2p_status = row.D_ALERT_STATUS_P2P
        expense_status = row.D_ALERT_STATUS_CONSOLIDATED_EXPENSE
        
        # Determine ownership status
        is_owned = (p2p_status == "Owned & Enabled" or expense_status == "Owned & Enabled")
        is_pending = (p2p_status == "Owned, Not Yet Enabled" or expense_status == "Owned, Not Yet Enabled")
        
        # Store status
        if is_owned:
            status = "Owned & Enabled"
        elif is_pending:
            status = "Owned, Not Yet Enabled"
        else:
            status = "Product Not Owned"
        
        all_entitlements[product_name] = status
        
        # Map to agent_mapping Product values
        if product_name in _ENTITLEMENT_TO_PRODUCT:
            for product in _ENTITLEMENT_TO_PRODUCT[product_name]:
                if is_owned:
                    owned_products.add(product)
                else:
                    not_owned_products.add(product)
    
    # Step 3: Query all agents from agent_mapping table
    agent_query = f"""
    SELECT 
        Product_Area,
        Product,
        Agent,
        Release,
        Status,
        Designation,
        Description
    FROM `{PROJECT_ID}.{DATASET_ID}.agent_mapping`
    WHERE Release NOT IN ('R46', 'R47')
    ORDER BY Product_Area, Agent
    """
    
    agent_results = client.query(agent_query).result()
    

    # Step 4: Build output structure grouped by Product_Area
    categories = {}
    total_agents = 0
    accessible_agents = 0
    
    for row in agent_results:
        total_agents += 1
        
        product_area = row.Product_Area or "Other"
        product = row.Product or ""
        agent_name = row.Agent or "Unknown"
        release = row.Release or ""
        status = row.Status or ""
        designation=row.Designation or ""
        description=row.Description or ""
        
        # Determine accessibility
        is_accessible = product in owned_products
        
        if is_accessible:
            accessible_agents += 1
            access_status = "Accessible"
        else:
            access_status = "Requires SKU"
        
        # Build agent entry
        agent_entry = {
            "name": agent_name,
            "product": product,
            "release": release,
            "status": status,
            "accessible": is_accessible,
            "access_status": access_status,
            "designation": designation,
            "description": description
        }
        
        # Add to category (Product_Area)
        if product_area not in categories:
            categories[product_area] = {
                "name": product_area,
                "agents": [],
                "agent_count": 0,
                "accessible_count": 0
            }
        categories[product_area]["agents"].append(agent_entry)
        categories[product_area]["agent_count"] += 1
        if is_accessible:
            categories[product_area]["accessible_count"] += 1
    
    # Calculate percentage
    accessibility_pct = round((accessible_agents / total_agents * 100), 0) if total_agents > 0 else 0


    #Get whether the client has platform plus access or not
   
    platform_query = f"""
    SELECT SF_ACCT_NAME, PRODUCT_NAME FROM `{PROJECT_ID}.{DATASET_ID}.product_mapping`
    WHERE SF_ACCT_NAME LIKE @client_name AND PRODUCT_NAME='Platform Plus'"""

    platform_job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("client_name", "STRING", f"%{client_name}%")
        ]
    )

    platform_results = client.query(platform_query, job_config=platform_job_config).result()
    platform_plus = platform_results.total_rows > 0

    # Step 5: Build final output
    output = {
        "client_name": client_full_name or client_name,
        "summary": {
            "total_agents": total_agents,
            "customer_accessible": accessible_agents,
            "currently_active": "[PENDING]",
            "volume_12_mo": "[PENDING]"
        },
        "entitlements": all_entitlements,  # All products with their status
        "owned_products": sorted(list(owned_products)),
        "not_owned_products": sorted(list(not_owned_products - owned_products)),
        "agent_studio": {
            "enabled": len(owned_products) > 0,
            "description": f"With Coupa Compose, {client_full_name or client_name} can build custom AI agents tailored to specific workflows. Current portfolio unlocks access to Agent Studio for process automation."
        },
        "categories": list(categories.values()),
        "platform_plus": platform_plus,
    }
    
    return output


def get_client_agent_access_json(client_name: str) -> str:
    """Get agent access as formatted JSON string."""
    result = get_client_agent_access(client_name)
    return json.dumps(result, indent=2)


if __name__ == "__main__":
    result = get_client_agent_access("Casey's General Stores")
    print(json.dumps(result, indent=2))