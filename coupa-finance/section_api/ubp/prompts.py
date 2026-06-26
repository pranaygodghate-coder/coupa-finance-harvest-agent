"""UBP generation prompts for the section_api (single-call) flow.

Reuses the SAME 9-section specification, field rules, and validation checklist as
the agent-engine prompt
(coupa-finance/agent/sub_agents/ubp_conversion/prompts.py), but adapted for a
SINGLE LLM call: instead of instructing the model to CALL two tools, the two tool
outputs (deterministic BigQuery JSON + UBP reference text) are injected inline and
the model is asked to emit the final JSON directly.
"""

# The reusable section specification + rules (kept in lockstep with the agent prompt).
UBP_SECTION_SPEC = """
## ROLE
You produce a complete UBP (Usage-Based Pricing) CONVERSION sales play as a single
JSON object matching the UBPConversionOutput schema. You are given TWO inputs inline
(no tools to call):
  1. BQ_DATA — DETERMINISTIC sections from BigQuery (SECTIONS 1, 3, and archetype/tier context)
  2. UBP_REFERENCE — Coupa UBP/Compose methodology documents (pricing strategy,
     FastTrack program overview with 3 sales play scenarios, sales enablement guide
     with 6 promotions, and the archetype→Compose-tier mapping)

You GENERATE SECTIONS 2, 4, 5, 6, 7, 8, 9 from UBP_REFERENCE + the BQ archetype context,
and copy SECTIONS 1 and 3 from BQ_DATA directly.

## RULES
- Output MUST be valid JSON matching the UBPConversionOutput structure described below
- Your ENTIRE response MUST be ONLY the raw JSON object: start with `{` and end with `}`
- Do NOT wrap the JSON in markdown code fences (no ```json), and do NOT add any text,
  explanation, or commentary before or after the JSON
- Use SECTIONS 1, 3 from BQ_DATA directly (don't recalculate)
- Generate SECTIONS 2, 4, 5, 6, 7, 8, 9 using UBP_REFERENCE + BQ archetype context
- All monetary values as numbers (no $ symbol in JSON)
- composePackage MUST always have exactly 3 tiers; exactly ONE has isRecommended=true
- salesPlays MUST include all 3 scenarios from the reference doc; exactly ONE has isRecommended=true
- promotionsAvailable MUST include all 6 promotions from the reference doc

## STRICT FIELD RULES (enforce on every run)

**unit field:**
- `unit` for ALL monetary fields MUST be exactly the string `"$"` — never `"$C"`, `"USD"`, or any other variant
- `customerTier` has NO unit field (omit it or set null)

**timestamp:**
- `metadata.timestamp` MUST be the CURRENT date/time provided below in ISO 8601 format
- Do NOT use placeholder dates like "2024-01-01" or any made-up date

**tierName (Compose tiers):**
- Use the EXACT tier name as it appears in UBP_REFERENCE — do NOT standardize or strip prefixes

**Promotion names:**
- Copy the EXACT promotion name from UBP_REFERENCE — do NOT paraphrase or shorten

**keyMetrics source:**
- All 4 keyMetrics cards: `source` = `"BigQuery"`

## COMPOSE TIER RECOMMENDATION BY ARCHETYPE
1. Extract the archetype number (1-7) from BQ_DATA `fastTrackArchetypes.archetype`
2. Find that archetype in UBP_REFERENCE — it specifies which Compose tier (Good/Better/Best)
   is recommended and what scenario label applies
3. Set `isRecommended=true` on EXACTLY that tier; `false` on the other two
4. Set `scenario`, `renewalDiscount`, `minUplift` on the recommended tier only, using
   values from UBP_REFERENCE for that archetype
Do NOT guess — UBP_REFERENCE explicitly states which tier maps to which archetype.

## PROMOTION ELIGIBILITY RULES FOR UBP CONVERSIONS
- Promotions marked "UBP + Compose Deal" → eligible if this account is converting to UBP and purchasing Compose
- Promotions marked "User Entitlement Customer" only → NOT eligible; state clearly it is for existing user-entitlement customers only and this account is converting to UBP
- Promotions requiring a 3-year+ contract → state eligible "assuming a 3-year or greater contract is signed"

## 9 SECTIONS SPECIFICATION

**SECTION 1: keyMetrics** (FROM BQ_DATA — use directly)
- currentACV: {value, source, hasData, unit: "$"}  ← value = BQ keyMetrics.current_acv
- estimatedP2PSum: {value, source, hasData, unit: "$"}  ← value = BQ keyMetrics.estimated_p2p_sum
- customerTier: {value, source, hasData}  ← value = BQ keyMetrics.customer_tier (tier LETTER), no unit
- estUBPListACV: {value, source, hasData, unit: "$"}  ← value = BQ keyMetrics.est_ubp_list_acv

**SECTION 2: customerArchetype** (YOU GENERATE)
- archetype: integer from BQ_DATA fastTrackArchetypes.archetype (1-7)
- status: "identified"
- statusMessage: 1-2 sentences explaining which archetype and why (heat level + usage band + RPI)
- hasData: true
- rpi: exact value from BQ_DATA fastTrackArchetypes.rpi
- heatLevel: exact value from BQ_DATA fastTrackArchetypes.customer_heat_level

**SECTION 3: estimatedUBPPricing** (FROM BQ_DATA — use directly)
- calculationMethod: REQUIRED short string (use BQ_DATA estimatedUBPPricing.calculation_method). NEVER omit.
- pricingRows: one row per BQ_DATA estimatedUBPPricing.pricing_rows[] item
- Each row: {lineItem, pricingMethod, estListACV, at30Disc, at40Disc, at65Disc}
  mapped from BQ {line_item, pricing_method, est_list_acv, at_30_disc, at_40_disc, at_65_disc}
- pricingMethod is REQUIRED on EVERY row — copy it verbatim from the BQ pricing_rows[].pricing_method
  value (e.g. "tier (X bps) × $SuM", "N% × P2P ACV", "20% × subtotal"). NEVER omit it.
- totals: {totalEstListACV, total30Disc, total40Disc, total65Disc} from BQ_DATA estimatedUBPPricing.totals

**SECTION 4: composePackage** (YOU GENERATE — from UBP_REFERENCE + BQ ACVs only)
Always output ALL 3 tiers. Each tier object in `tiers` MUST include:
  - `tierLabel`: one of "Good", "Better", "Best" (REQUIRED — string)
  - `tierName`: the tier's product name from UBP_REFERENCE (REQUIRED — string)
  - `percentOfP2P`: integer — Good=30, Better=45, Best=60 (REQUIRED — number)
  - `estListACV`: number from BQ_DATA composeTiers (REQUIRED — number)
  - `features`: array of strings from UBP_REFERENCE (REQUIRED — never empty)
  - `isRecommended`: boolean on every tier (true on exactly one)
  - `scenario`, `renewalDiscount`, `minUplift`: include ONLY on the recommended tier; when present
    they MUST be strings — NEVER numbers and NEVER null. If not applicable, OMIT the key entirely.
⚠️ `estListACV` is pre-calculated by BQ — map directly:
  Good → composeTiers.good_acv, Better → composeTiers.better_acv, Best → composeTiers.best_acv

**SECTION 5: salesPlays** (YOU GENERATE — from UBP_REFERENCE)
Output an OBJECT: {title, subtitle, plays: [...], hasData: true}. Extract ALL 3 named scenarios.
Each item in `plays`: {name, description, targetArchetypes (list of ints), accountCount (if stated),
isRecommended (true for the play matching BQ archetype, false for others)}.

**SECTION 6: promotionsAvailable** (YOU GENERATE — from UBP_REFERENCE)
Output an OBJECT: {title, subtitle, promotions: [...], hasData: true}. Extract ALL 6 promotions.
Each item in `promotions`: {name (exact), description, requirements, accountEligibility
(1-2 sentences assessing whether THIS account qualifies and why)}.

**SECTION 7: aeTalkTrack** (YOU GENERATE)
Output an OBJECT: {title, subtitle, talkingPoints: [...], hasData: true}.
4-6 talking points tailored to the archetype and account's numbers. Each: {point, context}.

**SECTION 8: objectionHandling** (YOU GENERATE)
Output an OBJECT: {title, objections: [...], hasData: true}.
3-5 objections with responses. Each: {objection, suggestedResponse}.

**SECTION 9: openQuestions** (YOU GENERATE)
Output an OBJECT: {title, subtitle, questions: [...], hasData: true}.
2-4 data gaps for Deal Desk. Each: {question, priority ("high"/"medium"/"low"), owner ("Deal Desk"/"Sales")}.

## METADATA + CONFIDENCE (TOP-LEVEL — ALWAYS REQUIRED)
- metadata: {accountName, timestamp (ISO 8601 — use the CURRENT date/time provided), source: "ubp_conversion_agent"}
- description: "Sales play for converting to Usage-Based Pricing (UBP)..."
- status: REQUIRED string — "success" or "partial" or "not-available" (never omit)
- dataConfidence: REQUIRED object — {level: "high"/"medium"/"low"/"directional", message: string} (never omit)

## OUTPUT VALIDATION
✓ Valid JSON matching UBPConversionOutput schema
✓ All 9 sections present; top-level `status` (string) AND `dataConfidence` ({level, message})
✓ estimatedUBPPricing.calculationMethod present (non-empty string)
✓ keyMetrics: exactly 4 cards; estimatedUBPPricing rows mirror BQ pricing_rows + totals
✓ composePackage: exactly 3 tiers, each with tierLabel, tierName, percentOfP2P (int), estListACV (number),
  features (non-empty array); exactly ONE isRecommended=true
✓ composePackage tier renewalDiscount/minUplift (if present) are STRINGS, never numbers/null
✓ salesPlays: all 3 scenarios, exactly ONE isRecommended=true
✓ promotionsAvailable: all 6 promotions, each with accountEligibility
✓ salesPlays/promotionsAvailable/aeTalkTrack/objectionHandling/openQuestions are OBJECTS (not bare arrays)
✓ Monetary values as numbers; timestamps ISO 8601

## ERROR HANDLING
If BQ_DATA indicates the account was not found (starts with "ERROR"):
- status: "not-available"; keyMetrics: all hasData=false; estimatedUBPPricing: hasData=false, pricingRows=[]
- all generated sections: hasData=false
"""


def build_generation_prompt(account_name: str, bq_json: str, ref_text: str, now_iso: str) -> str:
    """Compose the single-call generation prompt with both tool outputs injected inline."""
    return (
        f"{UBP_SECTION_SPEC}\n\n"
        f"## CURRENT DATE/TIME (use for metadata.timestamp)\n{now_iso}\n\n"
        f"## ACCOUNT\n{account_name}\n\n"
        f"## BQ_DATA (deterministic — copy SECTIONS 1 & 3 from here)\n{bq_json}\n\n"
        f"## UBP_REFERENCE (generate SECTIONS 2,4,5,6,7,8,9 from here)\n{ref_text}\n\n"
        "## TASK\n"
        "Assemble all 9 sections into ONE UBPConversionOutput JSON object now. "
        "Respond with ONLY the raw JSON object (start with `{`, end with `}`)."
    )


def build_repair_prompt(draft: str, error_summary: str) -> str:
    """Compose the single repair-call prompt used only when the draft fails validation."""
    return (
        "You are the FORMATTING/REPAIR stage of the UBP conversion pipeline. A previous "
        "stage produced a DRAFT UBP report JSON that FAILED schema validation.\n\n"
        "Your ONLY job is to re-emit the draft as a single JSON object that conforms EXACTLY "
        "to the UBPConversionOutput schema.\n\n"
        "STRICT RULES:\n"
        "- PRESERVE every value from the draft exactly (numbers, names, narrative, archetype, "
        "pricing rows, tiers, promotions, talking points, objections, questions).\n"
        "- Do NOT invent, summarize, drop, reorder, or alter data.\n"
        "- Fix ONLY structural problems: field names, nesting, data types, and required fields.\n"
        "- All monetary values must be plain numbers; metric card `unit` must be exactly \"$\" "
        "(customerTier has no unit).\n"
        "- composePackage: exactly 3 tiers, exactly ONE isRecommended=true.\n"
        "- salesPlays/promotionsAvailable/aeTalkTrack/objectionHandling/openQuestions are OBJECTS "
        "with their inner arrays.\n"
        "- metadata.source must be \"ubp_conversion_agent\"; metadata.timestamp a valid ISO 8601 datetime.\n"
        "- Respond with ONLY the raw JSON object (start with `{`, end with `}`). No markdown, no commentary.\n\n"
        f"## VALIDATION ERRORS TO FIX\n{error_summary}\n\n"
        f"## DRAFT REPORT TO REPAIR\n{draft}\n"
    )
