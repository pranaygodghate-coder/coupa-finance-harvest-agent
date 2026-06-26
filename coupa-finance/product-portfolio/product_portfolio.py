"""
Product Portfolio Checker for Coupa Finance
Queries BigQuery product_mapping table and categorizes products by heat level.
Uses Gemini LLM to generate descriptions for at-risk/upsell products.
"""

from google.cloud import bigquery
from datetime import datetime
import json
import vertexai
from vertexai.generative_models import GenerativeModel
from dotenv import load_dotenv
import os

load_dotenv()

# Configuration
PROJECT_ID = os.getenv("GCP_PROJECT_ID")
DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE")
LOCATION = os.getenv("GCP_REGION")

# Initialize Vertex AI
vertexai.init(project=PROJECT_ID, location=LOCATION)


def generate_upsell_descriptions(products: list, client_name: str) -> dict:
    """
    Use Gemini LLM to generate unique descriptions for each at-risk product.
    
    Args:
        products: List of at-risk product entries
        client_name: Client company name
        
    Returns:
        dict: Mapping of product names to LLM-generated descriptions
    """
    if not products:
        return {}
    
    descriptions = {}
    
    try:
        model = GenerativeModel("gemini-2.5-flash")
        
        # Build product list for prompt
        product_list = "\n".join([
            f"{i+1}. {p['productName']} (Category: {p['productGroup']})" 
            for i, p in enumerate(products)
        ])
        
        prompt = f"""You are a Coupa product expert. For the client "{client_name}", generate a short 1-2 sentence description for each at-risk product below.

Each description should explain:
- What the product does (its purpose/functionality)
- Why it might be underutilized or at risk

Be specific to each product. Do NOT use generic text.

At-Risk Products:
{product_list}

Return ONLY a valid JSON object with exact product names as keys:
{{
  "Pay - Early Payment Discounts": "Enables suppliers to offer discounts for early invoice payment. Low transaction volume suggests untapped working capital optimization opportunities.",
  "Pay - Payments": "Automates payment processing across multiple channels. Minimal payment activity indicates potential integration or adoption barriers."
}}

Generate unique descriptions for ALL {len(products)} products listed above."""

        response = model.generate_content(prompt)
        response_text = response.text.strip()
        
        # Clean up markdown code blocks if present
        if "```json" in response_text:
            response_text = response_text.split("```json")[1].split("```")[0]
        elif "```" in response_text:
            parts = response_text.split("```")
            if len(parts) >= 2:
                response_text = parts[1]
                if response_text.startswith("json"):
                    response_text = response_text[4:]
        
        descriptions = json.loads(response_text.strip())
        print(f"LLM generated {len(descriptions)} descriptions")
        
    except Exception as e:
        print(f"LLM batch call failed: {e}")
        # Fallback: Generate individual descriptions
        descriptions = _generate_individual_descriptions(products, client_name)
    
    return descriptions


def _generate_individual_descriptions(products: list, client_name: str) -> dict:
    """
    Fallback: Generate descriptions one product at a time if batch fails.
    """
    descriptions = {}
    
    # Product-specific fallback descriptions
    product_info = {
        "Pay - Early Payment Discounts": "Enables dynamic discounting to capture early payment savings. Consider reviewing supplier enrollment and discount thresholds.",
        "Pay - Payments": "Automates supplier payments across multiple channels. Low volume may indicate integration gaps or manual payment preferences.",
        "Pay - Virtual Cards": "Provides secure virtual card payments with rebate opportunities. Review card acceptance rates and supplier enablement.",
        "Treasury Sandbox": "Testing environment for Treasury configurations. Limited use suggests team may need training before production rollout.",
        "Treasury Foundation": "Core treasury management platform. Underutilization indicates potential gaps in cash visibility workflows.",
        "SWIFT Services": "Enables SWIFT messaging for international payments. Review connectivity setup and transaction routing.",
        "Trade & Risk": "Manages FX exposure and trade finance. Consider demonstrating hedging capabilities to finance team.",
        "Payments (Treasury + ERP)": "Integrates treasury payments with ERP systems. Check integration health and payment routing rules.",
    }
    
    for product in products:
        name = product["productName"]
        group = product["productGroup"]
        
        if name in product_info:
            descriptions[name] = product_info[name]
        else:
            # Generic but category-aware fallback
            descriptions[name] = f"{group} module showing low engagement. Schedule product review to identify adoption barriers and demonstrate value."
    
    return descriptions

def get_client_product_portfolio(client_name: str) -> dict:
    """
    Get product portfolio for a given client, categorized by heat level.
    
    Args:
        client_name: The SF_ACCT_NAME to search for (e.g., "Casey's General Stores")
    
    Returns:
        dict: JSON structure with products categorized by health status
    """
    client = bigquery.Client(project=PROJECT_ID)
    
    # Query product_mapping table for this client
    query = f"""
    SELECT 
        SF_ACCT_ID,
        SF_ACCT_NAME,
        SUBSCRIPTION_START_DATE,
        SUBSCRIPTION_END_DATE,
        PRODUCT_GROUP,
        PRODUCT_NAME,
        QUANTITY,
        PRODUCT_HEAT_LEVEL
    FROM `{PROJECT_ID}.{DATASET_ID}.product_mapping`
    WHERE LOWER(SF_ACCT_NAME) LIKE LOWER(@client_name)
    ORDER BY PRODUCT_GROUP, PRODUCT_NAME
    """
    
    query_not_owned=f"""
    SELECT 
        SF_ACCT_ID,
        SF_ACCT_NAME,
        D_CORE_VS_POWER_APPS,
        PRODUCT_GROUP,
        PRODUCT_NAME,
        D_ALERT_STATUS_P2P,
        D_ALERT_STATUS_CONSOLIDATED_EXPENSE,
        CREATED_AT
    FROM `{PROJECT_ID}.{DATASET_ID}.product_entitlement`
    WHERE LOWER(SF_ACCT_NAME) LIKE LOWER(@client_name)
    ORDER BY PRODUCT_GROUP, PRODUCT_NAME
"""
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("client_name", "STRING", f"%{client_name}%")
        ]
    )
    
    results = client.query(query, job_config=job_config).result()
    results_not_owned=client.query(query_not_owned,job_config=job_config).result()

    grouped_product={}
    # Initialize categories
    owned_and_performing = []      # Successful
    owned_but_concerned = []       # Concerned
    not_owned_upsell = []          # At Risk
    
    client_full_name = None
    sf_acct_id = None
    
    for row in results:
        if client_full_name is None:
            client_full_name = row.SF_ACCT_NAME
            sf_acct_id = row.SF_ACCT_ID
        
        product_group = row.PRODUCT_GROUP or ""
        product_name = row.PRODUCT_NAME or ""
        heat_level = row.PRODUCT_HEAT_LEVEL or ""
        quantity = row.QUANTITY
        start_date = row.SUBSCRIPTION_START_DATE
        end_date = row.SUBSCRIPTION_END_DATE
        
        # Build product entry
        product_entry = {
            "productGroup": product_group,
            "productName": product_name,
            "productHeat": heat_level,
            "quantity": float(quantity) if quantity else None,
            "subscriptionStartDate": str(start_date) if start_date else None,
            "subscriptionEndDate": str(end_date) if end_date else None
        }
        group_product_entry={
            "productName":product_name,
            "productHeat":heat_level,
        }
        
        if product_group not in grouped_product:
            grouped_product[product_group]={"products":[]}
        grouped_product[product_group]["products"].append(group_product_entry)

        # Categorize based on heat level
        heat_lower = heat_level.lower() if heat_level else ""
        
        if heat_lower == "successful":
            product_entry["healthColor"] = "green"
            owned_and_performing.append(product_entry)
        elif heat_lower == "concerned" or heat_lower=="at risk":
            product_entry["healthColor"] = "orange"
            owned_but_concerned.append(product_entry)
        else:
            # Default to concerned if unknown
            product_entry["healthColor"] = "orange"
            owned_but_concerned.append(product_entry)
        
    for item in results_not_owned:
        product_group = item.PRODUCT_GROUP or ""
        product_name = item.PRODUCT_NAME or ""
        status=item.D_ALERT_STATUS_P2P or "Not Owned"
        product_entry = {
                "productGroup": product_group,
                "productName": product_name,
                "status":status,
        }
        
        

        

        if status.lower()=="product not owned":
            product_entry["healthColor"]="gray"
            not_owned_upsell.append(product_entry)
            group_product_entry={
            "productName":product_name,
            "productHeat":status.lower(),
        }
            if product_group not in grouped_product:
                grouped_product[product_group]={"products":[]}
            grouped_product[product_group]["products"].append(group_product_entry)
        
    # ========== LLM DESCRIPTION FOR AT-RISK PRODUCTS ==========
    if not_owned_upsell:
        # Call Gemini to generate descriptions
        llm_descriptions = generate_upsell_descriptions(
            not_owned_upsell, 
            client_full_name or client_name
        )
        
        # Add description to each at-risk product
        for product in not_owned_upsell:
            product_name = product["productName"]
            if product_name in llm_descriptions:
                product["llmDescription"] = llm_descriptions[product_name]
            else:
                # Fallback description if LLM didn't return one
                product["llmDescription"] = (
                    f"This product is showing signs of risk. "
                    f"Review usage metrics and consider scheduling a check-in "
                    f"to understand adoption barriers and improve engagement."
                )
    # ==========================================================
    
    # Build summary statistics
    total_products = len(owned_and_performing) + len(owned_but_concerned) + len(not_owned_upsell)
    
    # Build final output
    output = {
        "metadata": {
            "companyName": client_full_name or client_name,
            "sfAccountId": sf_acct_id,
            "generatedAt": datetime.utcnow().isoformat() + "Z",
            "dataSource": "product_mapping",
            "dataSourceDescription": "Entitlements from Coupa Customer 360. Health colors pull from the Current Active Subscriptions Product Heat column where available; otherwise derived from live usage metrics."
        },
        "healthColorLegend": {
            "successfulActive": "green",
            "concernedUnderused": "orange", 
            "notOwned": "gray"
        },
        "portfolio": {
            "ownedAndPerforming": {
                "title": "OWNED & PERFORMING",
                "description": "Products with healthy usage and adoption",
                "healthColor": "green",
                "count": len(owned_and_performing),
                "products": owned_and_performing
            },
            "ownedButConcerned": {
                "title": "OWNED BUT CONCERNED / UNDERUSED",
                "description": "Products owned but showing signs of underutilization",
                "healthColor": "orange",
                "count": len(owned_but_concerned),
                "products": owned_but_concerned
            },
            "notOwnedUpsell": {
                "title": "NOT OWNED — UPSELL / CROSS-SELL",
                "description": "Products at risk or opportunities for expansion",
                "healthColor": "gray",
                "count": len(not_owned_upsell),
                "products": not_owned_upsell
            }
        },
        "summary": {
            "totalProducts": total_products,
            "successfulCount": len(owned_and_performing),
            "concernedCount": len(owned_but_concerned),
            "atRiskCount": len(not_owned_upsell),
            "healthPercentage": round((len(owned_and_performing) / total_products * 100), 1) if total_products > 0 else 0
        },
        "heatmap": grouped_product
    }
    
    return output


def get_client_product_portfolio_json(client_name: str) -> str:
    """Get product portfolio as formatted JSON string."""
    result = get_client_product_portfolio(client_name)
    return json.dumps(result, indent=2)


def list_all_clients() -> list[dict]:
    """List all unique clients in the product_mapping table."""
    client = bigquery.Client(project=PROJECT_ID)
    
    query = f"""
    SELECT DISTINCT 
        SF_ACCT_ID,
        SF_ACCT_NAME
    FROM `{PROJECT_ID}.{DATASET_ID}.product_mapping`
    ORDER BY SF_ACCT_NAME
    """
    
    results = client.query(query).result()
    
    clients = []
    for row in results:
        clients.append({
            "sfAccountId": row.SF_ACCT_ID,
            "accountName": row.SF_ACCT_NAME
        })

    return clients


if __name__ == "__main__":
    # Test with White Cap (has at-risk products)
    result = get_client_product_portfolio("White Cap")
    print(json.dumps(result, indent=2))