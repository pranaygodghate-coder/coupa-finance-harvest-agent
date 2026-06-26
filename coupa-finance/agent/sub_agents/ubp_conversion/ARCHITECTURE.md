# UBP Conversion Agent — Architecture

## Overview

The UBP Conversion Agent produces a single Pydantic-validated `UBPConversionOutput`
JSON describing a Usage-Based Pricing (UBP) + Coupa Compose sales play for an account.

It runs **two tools in parallel**, then the LLM assembles all 10 sections:

1. **`read_account_pricing_from_bq(account_name)`** → DETERMINISTIC sections **1, 3, 5** (calculated from BigQuery).
2. **`read_ubp_reference_data()`** → Coupa UBP / Compose methodology PDFs (no arguments; fixed GCS folder).
3. **LLM** → generates narrative sections **2, 4, 6–10** using the reference docs + archetype context from BQ.
4. **Output** → all 10 sections combined and validated against `UBPConversionOutput`.

**Key principle:** Deterministic (BQ) sections are used as-is and never recalculated by the LLM.
Narrative sections come from the reference documents.

---

## Files

| File | Purpose |
|------|---------|
| `agent.py` | Defines `root_agent` (`gemini-2.5-flash`), registers the 2 tools, sets `output_schema=UBPConversionOutput`. |
| `prompts.py` | `UBP_CONVERSION_AGENT_PROMPT` — 2-tool parallel workflow + 10-section spec. |
| `schemas/models.py` | All Pydantic models (active schema). Re-exported via `schemas/__init__.py`. |
| `tools/ubp_tool_big_quey.py` | `read_account_pricing_from_bq` — BigQuery lookup + deterministic calculations. |
| `tools/ubp_file_reader.py` | `read_ubp_reference_data` — reads 3 UBP reference PDFs from GCS with timestamp cache. |

> The active schema package is `schemas/` (`models.py`). There is no standalone `schemas.py`.

---

## Data Sources (3 BigQuery tables)

| Table | Fields used |
|-------|-------------|
| `header_data` | `SF_ACCT_ID`, `SF_ACCT_NAME`, `OPEN_RENEWAL_ACV_CONVERTED_TOTAL`, `prior_acv`, `CVM_CUSTOMER_RATING`, `CUSTOMER_HEAT_LEVEL` |
| `value_snapshot` | `customer_name`, `po_spend` |
| `coupa_compose_pricing` | pricing tiers **A–Q**: `tier`, `min_spend`, `max_spend`, `p2p_bps`, `implied_rate`, `notes` |

The pricing tier is resolved by joining `po_spend` into the band
`min_spend <= po_spend < max_spend` (top band has `max_spend IS NULL`).

---

## Section ownership

| Section | Field | Source |
|---------|-------|--------|
| 1 | `keyMetrics` | BQ (deterministic) |
| 2 | `customerArchetype` | LLM (uses BQ archetype, RPI, heatLevel) |
| 3 | `estimatedUBPPricing` | BQ (deterministic) |
| 4 | `composePackage` | LLM (uses BQ `composeTiers` ACVs) |
| 5 | `fastTrackArchetypes` | LLM highlights the BQ-selected archetype |
| 6 | `salesPlays` | LLM |
| 7 | `promotionsAvailable` | LLM |
| 8 | `aeTalkTrack` | LLM |
| 9 | `objectionHandling` | LLM |
| 10 | `openQuestions` | LLM |

---

## Data flow

```
User: "Show UBP conversion for <account>"
                │
        ┌───────┴────────────────────────────┐
        │ (PARALLEL)                          │
 ┌──────▼───────────────────┐   ┌─────────────▼──────────────┐
 │ read_account_pricing_    │   │ read_ubp_reference_data()  │
 │ from_bq(account_name)    │   │ (no args, fixed GCS folder)│
 │ → BigQuery               │   │ → 3 UBP/Compose PDFs       │
 │ → SECTIONS 1, 3, 5       │   │ → methodology text         │
 │   + archetype/RPI/band   │   │                            │
 └──────────┬───────────────┘   └─────────────┬──────────────┘
            └──────────────┬──────────────────┘
                           │
            ┌──────────────▼───────────────┐
            │ LLM assembles 10 sections:   │
            │ • uses 1,3,5 from BQ as-is   │
            │ • generates 2,4,6–10         │
            │ • highlights ONE archetype   │
            └──────────────┬───────────────┘
                           │
            ┌──────────────▼───────────────┐
            │ UBPConversionOutput (valid)  │
            └──────────────────────────────┘
```

---

## BQ tool output (sections 1, 3, 5)

```json
{
  "keyMetrics": {
    "current_acv": 3600000.0,
    "estimated_p2p_sum": 9950000000.0,
    "customer_tier": "Q",
    "customer_tier_bps": 2.5,
    "est_ubp_list_acv": 248750000.0
  },
  "composeTiers": { "good_acv": ..., "better_acv": ..., "best_acv": ... },
  "estimatedUBPPricing": {
    "pricing_rows": [ { "line_item": "P2P (Anchor SKU)", "est_list_acv": ..., "at_30_disc": ..., "at_40_disc": ..., "at_65_disc": ... }, "... 7 more ..." ],
    "totals": { "total_est_list_acv": ..., "total_30_disc": ..., "total_40_disc": ..., "total_65_disc": ... }
  },
  "fastTrackArchetypes": {
    "rpi": 0.0,
    "usage_band": "high",
    "is_healthy": true,
    "net_price_at_40_disc": 433422000.0,
    "customer_heat_level": "Successful",
    "archetype": 5
  },
  "pricingBand": { "tier": "Q", "p2p_bps": 2.5, "implied_rate": 0.025 }
}
```

> `customerTier.value` in the final output is the tier **letter** (e.g. `"Q"`).
> `MetricCard.value` accepts `float | str` to support this.

---

## Pricing rows (section 3)

8 line items, each with list ACV + 30% / 40% / 65% discounted values:

| # | Line item | List ACV basis |
|---|-----------|----------------|
| 1 | P2P (Anchor SKU) | `po_spend × implied_rate` (= P2P) |
| 2 | Coupa Compose Multi | 45% of P2P |
| 3 | InvoiceSmash | 12% of P2P |
| 4 | Sourcing | 20% of P2P |
| 5 | CLM | 40% of P2P |
| 6 | Adv Analytics | 15% of P2P |
| 7 | Open Business Network | 10% of P2P |
| 8 | Premium Support | 20% of the sum of rows 1–7 |

Discount columns: `at30Disc = list × 0.70`, `at40Disc = list × 0.60`, `at65Disc = list × 0.35`.

> `pricingMethod` is **not** emitted by the tool — the frontend renders the method labels.

---

## Notes

- **No caching.** Each call queries BigQuery live (sub-second for these parameterized lookups).
- **Account matching** is case-insensitive with fuzzy `LIKE` fallback on both `SF_ACCT_NAME` and `customer_name`.
- **Null handling.** Missing numeric fields default to 0; `prior_acv == 0` yields `rpi = 0`.
- **Errors** return a descriptive `ERROR: ...` string instead of raising.
