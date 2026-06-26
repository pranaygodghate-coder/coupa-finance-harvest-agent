# FastTrack Archetypes — Decision Tree

## Overview

Every account is classified into one of **7 archetypes** using a deterministic
3-level decision tree computed in `read_account_pricing_from_bq`. Inputs:

1. **Usage band** — derived from UBP pricing vs. current ACV (low / normal / high).
2. **Customer health** — `CUSTOMER_HEAT_LEVEL` (`"Successful"` = healthy, else churn-risk).
3. **RPI** — year-over-year growth, used only to split the high+healthy case.

---

## Inputs

| Metric | Source | Definition |
|--------|--------|------------|
| `current_acv` | `header_data.OPEN_RENEWAL_ACV_CONVERTED_TOTAL` | Current annual contract value. |
| `prior_acv` | `header_data.prior_acv` | Prior-year ACV. |
| `est_ubp_list_acv` | `value_snapshot.po_spend × coupa_compose_pricing.implied_rate` | UBP list ACV (P2P anchor). |
| `net_price_at_40_disc` | sum of all 8 line items at 40% discount | UBP net price (matches pricing-table total). |
| `customer_heat_level` | `header_data.CUSTOMER_HEAT_LEVEL` | `"Successful"` → healthy. |
| `rpi` | `(current_acv - prior_acv) / prior_acv` | YoY growth (0 if `prior_acv == 0`). |

---

## Usage band

```
est_ubp_list_acv < current_acv                  → low     (UBP list cheaper than today)
net_price_at_40_disc > current_acv              → high    (even -40% UBP costs more than today)
otherwise                                       → normal  (current ACV sits in between)
```

---

## Decision tree

```
                 ┌───────────────┐
                 │  usage band?  │
                 └──┬────┬────┬──┘
            low ────┘    │    └──── high
             │        normal         │
        ┌────┴────┐  ┌──┴────┐   ┌───┴──────────────┐
     healthy?   healthy?   healthy?               (else)
     │     │    │     │     │                        │
    yes    no  yes    no   yes ── RPI ≤ 7% ─→ Arch 5 │
     │     │    │     │     │      RPI > 7% ─→ Arch 6 │
   Arch1 Arch2 Arch3 Arch4                       Arch 7
```

---

## Archetype definitions

| # | Name | Trigger | Recommended uplift |
|---|------|---------|--------------------|
| 1 | Legacy Lock-in | Low + Healthy | Flat ACV renewal |
| 2 | Retention Reset | Low + Churn Risk | Flat or lower ACV to save account |
| 3 | Reliable Riser | Normal + Healthy | Up to 7% uplift |
| 4 | At Risk Optimizer | Normal + Churn Risk | Flat ACV or up to 7% uplift |
| 5 | Capped Steady Grower | High + Healthy + RPI ≤ 7% | Up to 7% uplift |
| 6 | Fair Value Realizer | High + Healthy + RPI > 7% | Up to 10–20% uplift with discount exception |
| 7 | At Risk High Utilizer | High + Churn Risk | RPI ACV with exception discount |

---

## Pricing table (8 line items)

| # | Line item | List ACV basis |
|---|-----------|----------------|
| 1 | P2P (Anchor SKU) | `po_spend × implied_rate` |
| 2 | Coupa Compose Multi | 45% of P2P |
| 3 | InvoiceSmash | 12% of P2P |
| 4 | Sourcing | 20% of P2P |
| 5 | CLM | 40% of P2P |
| 6 | Adv Analytics | 15% of P2P |
| 7 | Open Business Network | 10% of P2P |
| 8 | Premium Support | 20% of the sum of rows 1–7 |

Discount columns per row: `@30% = list × 0.70`, `@40% = list × 0.60`, `@65% = list × 0.35`.

---

## Example: Progressive Corporation, The

**Input:** current ACV = $3.6M · po_spend = $9.95B · heat = "Successful" · tier = **Q** (`implied_rate = 0.025`)

**Derived:**
- `est_ubp_list_acv` = $9.95B × 0.025 = **$248.75M**
- `net_price_at_40_disc` (sum of all rows) = **$433.42M**
- `rpi` = 0 (prior_acv unavailable)

**Decision path:**
1. `net_price_at_40_disc ($433M) > current_acv ($3.6M)` → usage band = **high**
2. healthy (Successful) + RPI (0) ≤ 7% → **Archetype 5 — Capped Steady Grower**

---

## Implementation notes

- **No caching** — every call queries BigQuery live.
- **Case-insensitive** account matching with fuzzy `LIKE` fallback.
- **Null handling** — missing numerics default to 0; `prior_acv == 0` → `rpi = 0`.
- The tool returns the chosen `archetype` number; the LLM sets `isHighlighted=true`
  on that one archetype in section 5 and `false` on the rest.
