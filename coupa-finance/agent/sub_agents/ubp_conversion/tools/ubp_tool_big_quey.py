import json
import os
from concurrent.futures import ThreadPoolExecutor

from google.cloud import bigquery


BQ_PROJECT_ID = os.getenv("GCP_PROJECT_ID")
BQ_DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE")
BQ_HEADER_TABLE = os.getenv("BQ_HEADER_TABLE", "header_data")
BQ_VALUE_SNAPSHOT_TABLE = os.getenv("BQ_VALUE_SNAPSHOT_TABLE", "value_snapshot")
BQ_PRICING_TABLE = os.getenv("BQ_PRICING_TABLE", "coupa_compose_pricing")
BQ_PRODUCT_CATALOG_TABLE = os.getenv("BQ_PRODUCT_CATALOG_TABLE", "coupa_product_catalog")
BQ_ACCOUNT_PRODUCTS_TABLE = os.getenv("BQ_ACCOUNT_PRODUCTS_TABLE", "product_mapping")


def read_account_pricing_from_bq(account_name: str) -> str:
    """Fetch & calculate DETERMINISTIC sections from BigQuery for UBP analysis.
    
    ROLE IN PARALLEL ARCHITECTURE:
    This tool runs in PARALLEL with the AI agent. It calculates and returns
    DETERMINISTIC sections (1, 3, 5) based on data from BigQuery tables.
    
    The AI agent generates SECTIONS 2, 4, 6-10 from document materials.
    
    Both JSONs are later combined into a single UBPConversionOutput Pydantic model.
    
    DATA SOURCES (3 BigQuery tables):
    1. header_data: Account identity, current_acv, prior_acv, CVM rating, heat level
    2. value_snapshot: customer_name, po_spend (procurement volume)
    3. coupa_compose_pricing: pricing tiers (A-Q) with bps and implied rates
    
    DETERMINISTIC SECTIONS RETURNED:
    
    SECTION 1: keyMetrics (4 cards)
      - currentACV: From header_data.OPEN_RENEWAL_ACV_CONVERTED_TOTAL
      - estimatedP2PSum: From value_snapshot.po_spend
      - customerTier: From coupa_compose_pricing.tier
      - estUBPListACV: Calculated as po_spend × implied_rate
    
    SECTION 3: estimatedUBPPricing
      - 8 line items (P2P, Compose Multi, InvoiceSmash, Sourcing, CLM, Analytics, Network, Support)
      - Each with estListACV and discount calculations (30%, 40%, 65%)
      - Totals row with sum of all line items
    
    SECTION 5: fastTrackArchetypes (archetype decision metadata)
      - archetype: integer 1-7 (deterministic — see decision tree)
      - usage_band: low / normal / high
      - is_healthy, rpi, net_price_at_40_disc, customer_heat_level
    
    AI AGENT GENERATES (from document materials):
    - SECTION 2: customerArchetype (narrative description)
    - SECTION 4: composePackage
    - SECTION 6: salesPlays
    - SECTION 7: promotionsAvailable
    - SECTION 8: aeTalkTrack
    - SECTION 9: objectionHandling
    - SECTION 10: openQuestions
    
    ARCHETYPE DECISION TREE (deterministic):
    - RPI = (current_acv - prior_acv) / prior_acv
    - net_price_40 = est_ubp_list_acv × 0.60  (UBP list at 40% discount)
    - Usage band:
        Low    : est_ubp_list_acv < current_acv          (UBP cheaper than today)
        High   : net_price_40     > current_acv          (even discounted UBP costs more)
        Normal : everything in between
    - Archetype map:
        Low    + Healthy           → 1  Legacy Lock-in       (Flat ACV)
        Low    + Churn Risk        → 2  Retention Reset      (Flat or lower ACV)
        Normal + Healthy           → 3  Reliable Riser       (Up to 7% uplift)
        Normal + Churn Risk        → 4  At Risk Optimizer    (Flat or up to 7% uplift)
        High   + Healthy + RPI≤7%  → 5  Capped Steady Grower (Up to 7% uplift)
        High   + Healthy + RPI>7%  → 6  Fair Value Realizer  (Up to 10-20% uplift)
        High   + Churn Risk        → 7  At Risk High Utilizer (RPI ACV + exception discount)
    
    Returns:
        str: JSON with sections 1, 3, 5 (deterministic) + staticData reference.
        On error, returns error message string.
    """
    if not account_name or not account_name.strip():
        return "ERROR: account_name is required."

    try:
        client = bigquery.Client(project=BQ_PROJECT_ID)

        # ── Query 1: header + snapshot + pricing tier ─────────────────────────
        pricing_query = f"""
        WITH header_row AS (
          SELECT
            SF_ACCT_ID,
            SF_ACCT_NAME,
            OPEN_RENEWAL_ACV_CONVERTED_TOTAL,
            prior_acv,
            SAFE_CAST(CVM_CUSTOMER_RATING AS FLOAT64) AS cvm_customer_rating,
            CUSTOMER_HEAT_LEVEL
          FROM `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_HEADER_TABLE}`
          WHERE LOWER(TRIM(SF_ACCT_NAME)) = LOWER(TRIM(@account_name))
             OR LOWER(TRIM(SF_ACCT_NAME)) LIKE CONCAT('%', LOWER(TRIM(@account_name)), '%')
          QUALIFY ROW_NUMBER() OVER (ORDER BY SF_ACCT_ID) = 1
        ),
        snapshot_row AS (
          SELECT
            customer_name,
            SAFE_CAST(po_spend AS FLOAT64) AS po_spend
          FROM `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_VALUE_SNAPSHOT_TABLE}`
          WHERE LOWER(TRIM(customer_name)) = LOWER(TRIM(@account_name))
             OR LOWER(TRIM(customer_name)) LIKE CONCAT('%', LOWER(TRIM(@account_name)), '%')
          QUALIFY ROW_NUMBER() OVER (ORDER BY customer_name) = 1
        )
        SELECT
          h.SF_ACCT_ID, h.SF_ACCT_NAME,
          h.OPEN_RENEWAL_ACV_CONVERTED_TOTAL, h.prior_acv,
          h.cvm_customer_rating, h.CUSTOMER_HEAT_LEVEL,
          s.customer_name, s.po_spend,
          p.tier, p.min_spend, p.max_spend, p.p2p_bps, p.implied_rate, p.notes
        FROM header_row h
        LEFT JOIN snapshot_row s
          ON LOWER(TRIM(h.SF_ACCT_NAME)) = LOWER(TRIM(s.customer_name))
          OR LOWER(TRIM(h.SF_ACCT_NAME)) LIKE CONCAT('%', LOWER(TRIM(s.customer_name)), '%')
          OR LOWER(TRIM(s.customer_name)) LIKE CONCAT('%', LOWER(TRIM(h.SF_ACCT_NAME)), '%')
        LEFT JOIN `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_PRICING_TABLE}` p
          ON s.po_spend IS NOT NULL
         AND s.po_spend >= p.min_spend
         AND (s.po_spend < p.max_spend OR p.max_spend IS NULL)
        ORDER BY p.min_spend DESC
        LIMIT 1
        """

        # ── Query 2: account products joined with catalog multipliers ─────────
        # LEFT JOIN so P2P rows (not in catalog) still appear with NULL acv_multiplier
        products_query = f"""
        SELECT
          pm.PRODUCT_NAME,
          pc.acv_multiplier
        FROM `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_ACCOUNT_PRODUCTS_TABLE}` pm
        LEFT JOIN `{BQ_PROJECT_ID}.{BQ_DATASET_ID}.{BQ_PRODUCT_CATALOG_TABLE}` pc
          ON LOWER(TRIM(pm.PRODUCT_NAME)) = LOWER(TRIM(pc.product_name))
        WHERE LOWER(TRIM(pm.SF_ACCT_NAME)) = LOWER(TRIM(@account_name))
           OR LOWER(TRIM(pm.SF_ACCT_NAME)) LIKE CONCAT('%', LOWER(TRIM(@account_name)), '%')
        """

        param = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("account_name", "STRING", account_name),
            ]
        )

        # ── Run both queries in parallel ──────────────────────────────────────
        def _run(q):
            return [dict(r.items()) for r in client.query(q, job_config=param).result()]

        with ThreadPoolExecutor(max_workers=2) as executor:
            f_pricing  = executor.submit(_run, pricing_query)
            f_products = executor.submit(_run, products_query)
            pricing_rows_raw = f_pricing.result()
            product_rows     = f_products.result()

        if not pricing_rows_raw:
            return (
                f"ERROR: No joined pricing row found for account '{account_name}'. "
                "Verify SF_ACCT_NAME and customer_name values in the source tables."
            )

        result = pricing_rows_raw[0]

        # Extract values
        current_acv       = float(result.get("OPEN_RENEWAL_ACV_CONVERTED_TOTAL") or 0)
        prior_acv         = float(result.get("prior_acv") or 0)
        po_spend          = float(result.get("po_spend") or 0)
        implied_rate      = float(result.get("implied_rate") or 0)
        p2p_bps           = float(result.get("p2p_bps") or 0)
        cvm_customer_rating = float(result.get("cvm_customer_rating") or 0)
        customer_heat_level = result.get("CUSTOMER_HEAT_LEVEL") or ""

        # Step 1: P2P anchor ACV  (tier bps × $SuM)
        est_ubp_list_acv = po_spend * (implied_rate / 100.0)
 

        # Step 2: Build pricing rows dynamically from product_mapping results
        # - If product name contains "p2p" → anchor SKU: tier bps × $SuM
        # - Otherwise → catalog multiplier: acv_multiplier% × P2P ACV
        pricing_rows = []

        for row in product_rows:
            product_name = row["PRODUCT_NAME"]
            if "p2p" in product_name.lower():
                # P2P anchor — tier calculation, catalog multiplier not used
                line_acv       = est_ubp_list_acv
                pricing_method = f"tier ({p2p_bps} bps) × $SuM"
            elif row["acv_multiplier"] is not None:
                # Catalog product — percentage of P2P ACV
                multiplier     = float(row["acv_multiplier"]) / 100.0
                line_acv       = est_ubp_list_acv * multiplier
                pricing_method = f"{int(row['acv_multiplier'])}% × P2P ACV"
            else:
                # In product_mapping but not in catalog — skip
                continue

            pricing_rows.append({
                "line_item":      product_name,
                "pricing_method": pricing_method,
                "est_list_acv":   round(line_acv, 2),
                "at_30_disc":     round(line_acv * 0.70, 2),
                "at_40_disc":     round(line_acv * 0.60, 2),
                "at_65_disc":     round(line_acv * 0.35, 2),
            })

        # Premium Support — always last, 20% of subtotal of all preceding rows
        base_sum             = sum(r["est_list_acv"] for r in pricing_rows)
        premium_support_base = base_sum * 0.20
        pricing_rows.append({
            "line_item":      "Premium Support",
            "pricing_method": "20% × subtotal",
            "est_list_acv":   round(premium_support_base, 2),
            "at_30_disc":     round(premium_support_base * 0.70, 2),
            "at_40_disc":     round(premium_support_base * 0.60, 2),
            "at_65_disc":     round(premium_support_base * 0.35, 2),
        })
        
        # Step 3: Totals
        total_est_list_acv = sum(row["est_list_acv"] for row in pricing_rows)
        total_30_disc = sum(row["at_30_disc"] for row in pricing_rows)
        total_40_disc = sum(row["at_40_disc"] for row in pricing_rows)
        total_65_disc = sum(row["at_65_disc"] for row in pricing_rows)
        
        # FastTrack Archetypes: 3-level usage band → health → RPI decision tree
        rpi = (current_acv - prior_acv) / prior_acv if prior_acv != 0 else 0
        # net_price_at_40_disc = sum of ALL line items at 40% discount (matches pricing table total)
        net_price_at_40_disc = total_40_disc
        is_healthy = customer_heat_level == "Successful"

        if est_ubp_list_acv < current_acv:
            usage_band = "low"     # UBP list price < current ACV → low usage
        elif net_price_at_40_disc > current_acv:
            usage_band = "high"    # UBP net (-40%) > current ACV → high usage
        else:
            usage_band = "normal"  # current ACV sits between list and net price

        if usage_band == "low":
            archetype = 1 if is_healthy else 2
        elif usage_band == "normal":
            archetype = 3 if is_healthy else 4
        else:  # high
            if is_healthy:
                archetype = 5 if rpi <= 0.07 else 6
            else:
                archetype = 7
        
        payload = {
            "projectId": BQ_PROJECT_ID,
            "datasetId": BQ_DATASET_ID,
            "accountName": account_name,
            "sourceTables": {
                "header": BQ_HEADER_TABLE,
                "valueSnapshot": BQ_VALUE_SNAPSHOT_TABLE,
                "pricing": BQ_PRICING_TABLE,
                "productCatalog": BQ_PRODUCT_CATALOG_TABLE,
                "accountProducts": BQ_ACCOUNT_PRODUCTS_TABLE,
            },
            "keyMetrics": {
                "current_acv": current_acv,
                "estimated_p2p_sum": po_spend,
                "customer_tier": result.get("tier"),
                "customer_tier_bps": p2p_bps,
                "est_ubp_list_acv": est_ubp_list_acv,
            },
            "composeTiers": {
                "good_acv": round(est_ubp_list_acv * 0.30, 2),
                "better_acv": round(est_ubp_list_acv * 0.45, 2),
                "best_acv": round(est_ubp_list_acv * 0.60, 2),
            },
            "estimatedUBPPricing": {
                "calculation_method": "simple tier lookup (P2P bps × $SuM) + Coupa Compose package + standard attach SKU premiums",
                "pricing_rows": pricing_rows,
                "totals": {
                    "total_est_list_acv": total_est_list_acv,
                    "total_30_disc": total_30_disc,
                    "total_40_disc": total_40_disc,
                    "total_65_disc": total_65_disc,
                },
            },
            "fastTrackArchetypes": {
                "rpi": rpi,
                "usage_band": usage_band,
                "is_healthy": is_healthy,
                "net_price_at_40_disc": round(net_price_at_40_disc, 2),
                "total_40_disc_sum": total_40_disc,
                "customer_heat_level": customer_heat_level,
                "archetype": archetype,
            },
            "pricingBand": {
                "tier": result.get("tier"),
                "p2p_bps": p2p_bps,
                "implied_rate": implied_rate,
            },
        }
        return json.dumps(payload, default=str, indent=2)
    except Exception as exc:
        return f"ERROR: BigQuery lookup failed for account '{account_name}': {exc}"
