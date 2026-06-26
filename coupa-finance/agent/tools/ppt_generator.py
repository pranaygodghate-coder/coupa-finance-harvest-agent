import os
import re
import json
import csv
import uuid
import threading
from io import BytesIO
from typing import Any, Optional
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
import logging

from google.adk.tools import ToolContext

# Must match STATE_KEY_BQ_ACCOUNT_DATA in tools/bq_account_reader.py
_STATE_KEY_BQ_ACCOUNT_DATA = "bq_account_data"

# In-memory store for the large (~143-key) PPT payload. The model emits the
# payload ONCE as a JSON string to store_ppt_json() and then calls
# generate_qbr_ppt() with only the short key. This keeps the generate_qbr_ppt
# tool call tiny, which avoids the intermittent "stops in the middle with no
# error" failure: a 143-argument structured function call on a thinking model can
# truncate mid-argument, producing an invalid call that ADK silently drops.
_PPT_SESSION_STORE: dict = {}

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# GCS bucket where finished PPTs are written so the backend can serve them.
_GCS_BUCKET = os.environ.get("GCS_BUCKET_NAME", "coupa-harvest-finance-v2")
_GCS_PPT_PREFIX = "ppt_outputs"
# Hard cap on the GCS upload so a slow/stalled upload fails fast with a visible
# ERROR instead of hanging the Agent Engine tool call (which then gets killed
# with no response -> the "stops mid-run without an error" symptom).
_GCS_UPLOAD_TIMEOUT_SECONDS = float(os.environ.get("GCS_UPLOAD_TIMEOUT_SECONDS", "60"))

# Cache the GCS client + bucket at module scope. Creating storage.Client() does
# credential discovery + metadata-server round-trips, which is the bulk of the
# per-upload latency (the ~34s seen on first use). Building it once and reusing
# it makes every subsequent upload single-shot and fast.
_GCS_BUCKET_HANDLE = None
_GCS_CLIENT_LOCK = threading.Lock()


def _get_gcs_bucket():
    """Return a cached GCS bucket handle, creating the client only once."""
    global _GCS_BUCKET_HANDLE
    if _GCS_BUCKET_HANDLE is not None:
        return _GCS_BUCKET_HANDLE
    with _GCS_CLIENT_LOCK:
        if _GCS_BUCKET_HANDLE is None:
            from google.cloud import storage as _gcs
            _GCS_BUCKET_HANDLE = _gcs.Client().bucket(_GCS_BUCKET)
    return _GCS_BUCKET_HANDLE


def _replace_in_paragraph(paragraph, replacements):
    # Paragraph-level pass so tokens split across multiple runs still replace.
    runs = paragraph.runs
    if not runs:
        return

    full_text = "".join(r.text for r in runs)
    if "{{" not in full_text:
        return

    new_text = full_text
    for tag, value in replacements.items():
        if tag in new_text:
            new_text = new_text.replace(tag, value)

    if new_text == full_text:
        return

    runs[0].text = new_text
    for r in runs[1:]:
        r.text = ""


def store_ppt_json(json_str: str) -> str:
    """Store the flat PPT payload (passed as a JSON STRING) and return a short key.

    The model must pass the payload as a JSON string here, then call
    generate_qbr_ppt(payload_key=<key>). Passing one string instead of a
    143-field structured tool call is far more robust against mid-call
    truncation on thinking models.

    Args:
        json_str: The complete flat PPT payload encoded as a JSON string.

    Returns:
        An 8-character key to pass to generate_qbr_ppt, or an ERROR string.
    """
    if isinstance(json_str, dict):
        # Model passed a dict despite the contract — accept it gracefully.
        json_payload = json_str
    else:
        try:
            json_payload = json.loads(json_str)
        except (json.JSONDecodeError, TypeError) as exc:
            pos = getattr(exc, "pos", 0) or 0
            start = max(0, pos - 60)
            end = min(len(json_str), pos + 60) if isinstance(json_str, str) else 0
            snippet = json_str[start:end] if isinstance(json_str, str) else ""
            return (
                f"ERROR: Invalid JSON for PPT payload at position {pos}: {exc}. "
                f"Context around error: ...{snippet}..."
            )

    if not isinstance(json_payload, dict):
        return f"ERROR: PPT payload must be a JSON object, got {type(json_payload).__name__}"

    key = str(uuid.uuid4())[:8]
    _PPT_SESSION_STORE[key] = json_payload
    logger.info("Stored PPT payload under key %s (%d keys)", key, len(json_payload))
    return key


def replace_text_in_shape(shape, replacements):
    """Recursively replace {{tag}} tokens in text frames, table cells, and grouped shapes."""
    if shape.has_text_frame:
        for paragraph in shape.text_frame.paragraphs:
            _replace_in_paragraph(paragraph, replacements)
    elif shape.has_table:
        for row in shape.table.rows:
            for cell in row.cells:
                for paragraph in cell.text_frame.paragraphs:
                    _replace_in_paragraph(paragraph, replacements)
    elif shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        for child_shape in shape.shapes:
            replace_text_in_shape(child_shape, replacements)


def generate_qbr_ppt(
    payload_key: str,
    tool_context: ToolContext = None,
) -> str:
    """Generate a QBR PowerPoint from a payload stored via store_ppt_json.

    Call store_ppt_json(json_str=...) FIRST to get the 8-char `payload_key`, then
    call this tool with that key. The stored payload is a FLAT dict whose keys
    match the {{placeholder}} tokens in templates/template.pptx. See
    templates/ppt_schema.json for the full list and description of every expected
    key. Keys beginning with '_' are treated as schema metadata and skipped.

    The BigQuery account data needed for slide-7 coloring is read automatically
    from session state (written by read_account_data_from_bq) — it is intentionally
    NOT a tool parameter so this call stays tiny and never truncates.

    Args:
        payload_key: The 8-char key returned by store_ppt_json. For backward
            compatibility a raw JSON string or dict is also accepted.
        tool_context: Auto-injected by ADK; provides access to session state.

    Returns:
        Status string with the GCS output URI.
    """
    try:
        # Resolve the payload: prefer the stored key, then fall back to a raw
        # dict / JSON string for backward compatibility.
        json_payload = _PPT_SESSION_STORE.get(payload_key) if isinstance(payload_key, str) else None
        logger.info("Generating QBR PPT for payload_key=%s (payload found: %s)", payload_key, json_payload is not None)
        if json_payload is None:
            if isinstance(payload_key, dict):
                json_payload = payload_key
            elif isinstance(payload_key, str):
                try:
                    json_payload = json.loads(payload_key)
                except json.JSONDecodeError:
                    return (
                        f"ERROR: Could not resolve payload_key '{payload_key[:50]}'. "
                        f"Call store_ppt_json first and pass the returned 8-char key."
                    )
            else:
                return f"ERROR: payload_key must be a str key, got {type(payload_key).__name__}"

        if not isinstance(json_payload, dict):
            return f"ERROR: resolved payload must be a dict, got {type(json_payload).__name__}"

        logger.info(
            "Starting QBR PPT generation for customer: %s",
            json_payload.get("customer_name", "Unknown"),
        )

        template_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "templates", "template.pptx"
        )

        if not os.path.exists(template_path):
            return f"ERROR: Template file not found at {template_path}"

        customer_name = json_payload.get("customer_name") or "Client"
        safe_name = "".join(
            c if c.isalnum() or c in (" ", "_", "-") else "_" for c in customer_name
        ).replace(" ", "_")
        output_filename = f"{safe_name}_QBR_Final.pptx"
        logger.info(f"Output filename: {output_filename}")

        replacements = {
            f"{{{{{key}}}}}": ("" if value is None else str(value))
            for key, value in json_payload.items()
            if not key.startswith("_")
        }
        logger.info(f"PPT Generator: Found {len(replacements)} tags to replace")

        try:
            prs = Presentation(template_path)
            for slide in prs.slides:
                for shape in slide.shapes:
                    replace_text_in_shape(shape, replacements)
        except Exception as _render_err:
            logger.exception("Template render/replace failed for %s", output_filename)
            return f"ERROR: Template render/replace failed: {_render_err}"

        # Resolve bq_account_data exclusively from session state (written by
        # read_account_data_from_bq). It is deliberately NOT a tool parameter so
        # the model can never stuff the large BigQuery blob into this call
        # (which would balloon the tool call and cause it to truncate/hang).
        def _is_usable_bq_data(value) -> bool:
            if isinstance(value, dict):
                return bool(value)
            if isinstance(value, str):
                stripped = value.strip()
                return bool(stripped) and not stripped.startswith("ERROR:")
            return False

        bq_account_data = None
        if tool_context is not None:
            try:
                state_data = tool_context.state.get(_STATE_KEY_BQ_ACCOUNT_DATA)
            except Exception:
                state_data = None
            if _is_usable_bq_data(state_data):
                logger.info("Using bq_account_data from session state")
                bq_account_data = state_data
            else:
                logger.warning("No usable bq_account_data in session state; slide-7 coloring will be skipped")

        # Apply slide-7 solution footprint tile colors.
        try:
            colored = apply_slide7_colors_from_bq(
                prs,
                customer_name,
                bq_account_data=bq_account_data,
            )
            logger.info(f"Slide-7 coloring applied to {colored} tiles")
        except Exception as _color_err:
            logger.warning(f"Slide-7 coloring failed (non-fatal): {_color_err}")

        # Save PPTX to bytes and upload directly to GCS (faster than file-like object).
        try:
            ppt_bytes_buffer = BytesIO()
            prs.save(ppt_bytes_buffer)
            ppt_bytes = ppt_bytes_buffer.getvalue()
            logger.info("PPTX rendered in-memory: %d bytes; starting GCS upload", len(ppt_bytes))
        except Exception as _save_err:
            logger.exception("PPTX save to memory failed for %s", output_filename)
            return f"ERROR: PPTX save failed: {_save_err}"

        gcs_uri = None
        try:
            import time as _time
            bucket = _get_gcs_bucket()
            blob = bucket.blob(f"{_GCS_PPT_PREFIX}/{output_filename}")
            # Force a single-shot (non-resumable) upload: chunk_size=None lets the
            # client send the whole object in one request, avoiding the extra
            # resumable-session round-trips. Fast for these few-MB decks.
            blob.chunk_size = None
            _upload_started = _time.perf_counter()
            blob.upload_from_string(
                ppt_bytes,
                content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                timeout=_GCS_UPLOAD_TIMEOUT_SECONDS,
            )
            gcs_uri = f"gs://{_GCS_BUCKET}/{_GCS_PPT_PREFIX}/{output_filename}"
            logger.info(
                "Uploaded to GCS → %s in %.2fs",
                gcs_uri,
                _time.perf_counter() - _upload_started,
            )
        except Exception as _gcs_err:
            logger.exception("GCS upload failed for %s", output_filename)
            return f"ERROR: GCS upload failed: {_gcs_err}"

        return f"SUCCESS: QBR PowerPoint generated and uploaded!\n\n☁️ GCS: {gcs_uri}"

    except Exception as e:
        import traceback
        return f"ERROR generating PPT: {str(e)}\n{traceback.format_exc()}"
    

"""
Slide 7 — Solution Footprint: Dynamic Tile Coloring Logic
==========================================================

This script demonstrates how the CVR Dashboard PPT Agent colors the
"Coupa Solution Footprint" slide (slide 7) based on the customer's
product entitlement and heat-level data from CSV files.

Color Legend:
  - Blue  (A3E1FF) = Owned & Enabled + Successful heat
  - Pink  (EF99D9) = Owned & Enabled + Concerned/At Risk heat, OR Owned Not Yet Enabled
  - Green (96EAAA) = Product Not Owned (expansion opportunity)
  - White (unchanged) = No data / always-available products (Marketplace, Mobile)

Data Sources:
  - harvest_c360_product_entitlement.csv → ownership status per product code
  - harvest_c360_product_mapping.csv → heat level per product (Successful / Concerned / At Risk)

How it works:
  1. read_structured_data() parses both CSVs and calls _build_footprint_data()
  2. _build_footprint_data() maps each slide tile → entitlement codes → ownership + heat → color
  3. generate_qbr_ppt() calls _apply_footprint_colors() on slide 7 to apply fills
  4. Footer is also dynamically updated (User Entitlements, Support, Renewal, Go Live)

Run this script standalone to test the coloring for any account:
  python slide7_footprint_logic.py --account "Caseys"
"""

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

# Color hex codes matching the PowerPoint legend
COLOR_BLUE = "A3E1FF"   # Current entitlements (owned + successful)
COLOR_PINK = "EF99D9"   # Unused or underused (owned + concerned/at-risk)
COLOR_GREEN = "96EAAA"  # Expansion opportunity (not owned)

# Path to local CSV cache (adjust if your environment is different)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_CACHE_DIR = os.path.join(BASE_DIR, "data", ".csv_cache")


# ═══════════════════════════════════════════════════════════════════════════════
# MAPPING: Slide Tile Text → Entitlement Product Codes
# ═══════════════════════════════════════════════════════════════════════════════
# Key   = normalized slide tile text (lowercase, whitespace-collapsed)
# Value = list of CSV PRODUCT_NAME codes from harvest_c360_product_entitlement.csv
#         If ANY code in the list is "Owned & Enabled", the tile is considered owned.

TILE_TO_ENTITLEMENT: dict[str, list[str]] = {
    # ── Strategic Sourcing column ──
    "sourcing":                                     ["SOURCING"],
    "sourcing optimization":                        ["CSO"],
    "category strategy (cirtuo)":                   ["CATEGORY_PLANNER"],

    # ── Contract Management column ──
    "contract lifecycle management standard":       ["CLM_ADJ"],
    "contract lifecycle management advanced":       ["CLMA"],
    "contract intelligence":                        ["CLMA"],

    # ── Supply Chain Collaboration column ──
    "purchase order collaboration":                 ["PO_COLLABORATION"],
    "purchase order collaboration intelligence":    ["PO_COLLABORATION"],
    "forecast collaboration":                       ["FORECAST_COLLABORATION"],
    "inventory collaboration":                      ["FORECAST_COLLABORATION"],

    # ── Procurement column ──
    "procurement":                                  ["OMA_ADJUST_PURCHASE"],
    "services procurement":                         ["CCW", "SERVICES_MAESTRO"],
    "storefront":                                   ["OMA_ADJUST_PURCHASE"],

    # ── Invoice column ──
    "invoicing":                                    ["COMPLIANT_INVOICING", "INVOICESMASH"],
    "invoicesmash":                                 ["INVOICESMASH"],
    "global invoice compliance":                    ["COMPLIANT_INVOICING"],
    "coupa archive":                                ["COMPLIANT_INVOICING"],

    # ── Expense column ──
    "expenses":                                     ["QUANTITY_EXPENSE"],
    "receipt digitization":                         ["QUANTITY_EXPENSE"],

    # ── Pay column ──
    "virtual card optimization":                    ["PAY - VIRTUAL CARDS"],
    "early payment discount":                       ["PAY - EARLY PAYMENT DISCOUNTS"],
    "digital payments":                             ["COUPA_PAY", "PAY - PAYMENTS"],

    # ── Suppliers & 3rd Party Risk column ──
    "supplier information management":              ["RPM_ADJ"],
    "risk & performance management":                ["RPMA"],
    "risk & performance management advanced":       ["RPMA"],
    "risk & exposure management":                   ["RPMA"],

    # ── Treasury Management column ──
    "cash management & forecasting":                ["TREASURY"],
    "in-house banking & intercompany netting":      ["TREASURY"],

    # ── Spend Analysis column ──
    "advanced analytics":                           ["ANALYTICS_ADJ", "AIC"],
    "ai classification":                            ["AIC"],

    # ── Supply Chain Design & Planning column ──
    "supply chain modeler":                         ["INVENTORY"],
    "supply chain demand modeler":                  ["INVENTORY"],
    "supply chain app studio":                      ["CATEGORY_PLANNER"],
    "supply chain ai-drive prescriptions":          ["INVENTORY"],

    # ── Platform & Ecosystem row ──
    "spendguard":                                   ["SPEND_GUARD"],
    "coupa navi\u2122":                             ["COUPA_NAVI_AI_AGENT"],  # ™ character
    "insights & prescriptions":                     ["ANALYTICS_ADJ"],
    "intake & orchestration":                       ["INTAKE"],
    "obn":                                          ["OBN"],
    "coupa app marketplace":                        [],  # always available — no coloring
    "mobile app":                                   [],  # always available — no coloring
    "inventory management":                         ["INVENTORY"],
}


# ═══════════════════════════════════════════════════════════════════════════════
# MAPPING: Entitlement Code → Product Mapping Names (for heat lookup)
# ═══════════════════════════════════════════════════════════════════════════════
# Key   = entitlement PRODUCT_NAME code (uppercase)
# Value = list of lowercase PRODUCT_NAME values from harvest_c360_product_mapping.csv
#         We look up the heat level for these names.

ENTITLEMENT_TO_HEAT_NAMES: dict[str, list[str]] = {
    "SOURCING":                     ["sourcing"],
    "CLM_ADJ":                      ["contract lifecycle management"],
    "INVOICESMASH":                 ["invoicesmash"],
    "COMPLIANT_INVOICING":          ["invoicesmash"],
    "ANALYTICS_ADJ":                ["advanced analytics"],
    "COUPA_PAY":                    ["pay - payments"],
    "PAY - PAYMENTS":               ["pay - payments"],
    "PAY - VIRTUAL CARDS":          ["pay - virtual cards"],
    "PAY - EARLY PAYMENT DISCOUNTS": ["pay - early payment discounts"],
    "OMA_ADJUST_PURCHASE":          ["p2p (procurement + invoicing)"],
    "RPM_ADJ":                      ["supplier information management (sim)"],
    "RPMA":                         ["risk and performance management",
                                     "risk and performance management advanced"],
    "OBN":                          ["open business network"],
    "QUANTITY_EXPENSE":             [],  # no mapping row typically
    "INVENTORY":                    [],
    "TREASURY":                     ["treasury foundation"],
}


# ═══════════════════════════════════════════════════════════════════════════════
# CORE LOGIC
# ═══════════════════════════════════════════════════════════════════════════════

def compute_tile_colors(
    entitlement_sets: dict[str, set[str]],
    heat_map: dict[str, str],
) -> dict[str, str]:
    """Determine the color for each slide tile based on ownership + heat.

    Logic per tile:
      1. Look up which entitlement codes map to this tile
      2. If ANY code is in 'owned' set:
         a. Check heat of the corresponding product_mapping name
         b. If heat is "Concerned" or "At Risk" → PINK
         c. Else → BLUE
      3. If ANY code is in 'not_enabled' set → PINK
      4. If ALL codes are in 'not_owned' set → GREEN
      5. If no codes defined (empty list) → None (skip)

    Returns:
        Dict mapping normalized tile text → color hex string.
    """
    owned = entitlement_sets["owned"]
    not_enabled = entitlement_sets["not_enabled"]
    not_owned = entitlement_sets["not_owned"]

    tile_colors: dict[str, str] = {}

    for tile_text, ent_codes in TILE_TO_ENTITLEMENT.items():
        if not ent_codes:
            continue  # No mapping — keep template default

        any_owned = any(code.upper() in owned for code in ent_codes)
        any_not_enabled = any(code.upper() in not_enabled for code in ent_codes)
        all_not_owned = all(code.upper() in not_owned for code in ent_codes)

        if any_owned:
            # Check heat level for concerned/at-risk detection
            is_concerned = False
            for code in ent_codes:
                heat_names = ENTITLEMENT_TO_HEAT_NAMES.get(code, [])
                for hname in heat_names:
                    h = heat_map.get(hname, "")
                    if h in ("Concerned", "At Risk"):
                        is_concerned = True
                        break
                if is_concerned:
                    break
            tile_colors[tile_text] = COLOR_PINK if is_concerned else COLOR_BLUE

        elif any_not_enabled:
            tile_colors[tile_text] = COLOR_PINK

        elif all_not_owned:
            tile_colors[tile_text] = COLOR_GREEN

    return tile_colors


def _extract_table_rows_from_bq_output(raw_bq_output: str, table_name: str) -> list[dict[str, Any]]:
    """Parse JSON-lines rows for a table section from read_account_data_from_bq output."""
    if not raw_bq_output:
        return []

    marker = f"TABLE: {table_name}"
    marker_idx = raw_bq_output.find(marker)
    if marker_idx < 0:
        return []

    section = raw_bq_output[marker_idx + len(marker):]
    next_marker_idx = section.find("TABLE:")
    if next_marker_idx >= 0:
        section = section[:next_marker_idx]

    rows: list[dict[str, Any]] = []
    for line in section.splitlines():
        payload = line.strip()
        if not payload or not payload.startswith("{"):
            continue
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)

    return rows


def _build_slide7_inputs_from_bq_account_data(
    bq_account_data: Optional[dict],
) -> Optional[tuple[dict[str, set[str]], dict[str, str]]]:
    """Build entitlement sets and heat map from preloaded BigQuery output."""
    if bq_account_data is None:
        return None

    if isinstance(bq_account_data, dict):
        ent_rows = bq_account_data.get("product_entitlement", [])
        map_rows = bq_account_data.get("product_mapping", [])
    elif isinstance(bq_account_data, str):
        if bq_account_data.strip().startswith("ERROR:"):
            return None
        ent_rows = _extract_table_rows_from_bq_output(
            bq_account_data,
            os.getenv("BQ_TABLE_ENTITLEMENT", "product_entitlement"),
        )
        map_rows = _extract_table_rows_from_bq_output(
            bq_account_data,
            os.getenv("BQ_TABLE_MAPPING", "product_mapping"),
        )
    else:
        return None

    entitlement_sets = {"owned": set(), "not_enabled": set(), "not_owned": set()}
    for row in ent_rows:
        code = str(row.get("PRODUCT_NAME", "")).strip().upper()
        if not code:
            continue
        status = str(row.get("D_ALERT_STATUS_P2P", "")).strip()
        if status == "Owned & Enabled":
            entitlement_sets["owned"].add(code)
        elif status == "Owned, Not Yet Enabled":
            entitlement_sets["not_enabled"].add(code)
        elif status == "Product Not Owned":
            entitlement_sets["not_owned"].add(code)

    heat_map: dict[str, str] = {}
    for row in map_rows:
        heat = str(row.get("PRODUCT_HEAT_LEVEL", "")).strip()
        if not heat:
            continue
        name = str(row.get("PRODUCT_NAME", "")).strip().lower()
        group = str(row.get("PRODUCT_GROUP", "")).strip().lower()
        if name:
            heat_map[name] = heat
        if group:
            heat_map[group] = heat

    if not any(entitlement_sets.values()) and not heat_map:
        return None

    return entitlement_sets, heat_map


def resolve_sf_names(account_dir: str) -> list[str]:
    """Auto-detect SF_ACCT_NAME(s) from the header CSV."""
    path = os.path.join(account_dir, "harvest_c360_header_data.csv")
    if not os.path.isfile(path):
        return []
    names = set()
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            n = row.get("SF_ACCT_NAME", "").strip()
            if n:
                names.add(n)
    return list(names)


# ═══════════════════════════════════════════════════════════════════════════════
# PPT APPLICATION (requires python-pptx)
# ═══════════════════════════════════════════════════════════════════════════════

def apply_colors_to_slide7(pptx_path: str, tile_colors: dict[str, str], output_path: str):
    """Open a PPTX template, apply tile colors on slide 7, save to output.

    Args:
        pptx_path: Path to the template PowerPoint file.
        tile_colors: Dict of normalized tile text → color hex.
        output_path: Where to save the colored PPTX.
    """
    try:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
    except ImportError:
        print("ERROR: python-pptx not installed. Run: pip install python-pptx")
        return

    prs = Presentation(pptx_path)

    if len(prs.slides) < 7:
        print("ERROR: Template has fewer than 7 slides")
        return

    slide = prs.slides[6]  # 0-indexed → slide 7
    colored = 0

    # Shapes to skip (headers, legend items, footer)
    skip_texts = {
        "coupa solution footprint", "coupa ai",
        "contract management", "supply chain collaboration",
        "supply chain design & planning", "procurement",
        "invoice", "expense", "pay", "suppliers & 3rd party risk",
        "strategic sourcing", "platform & ecosystem",
        "treasury management", "spend analysis",
        "current entitlements", "unused or underused", "expansion opportunity",
    }

    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue

        raw_text = shape.text_frame.text.strip()
        norm = re.sub(r"\s+", " ", raw_text).strip().lower()

        if not norm or norm in skip_texts:
            continue
        if "\u00a9" in raw_text or "coupa software" in norm:
            continue

        color_hex = tile_colors.get(norm)
        if color_hex:
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor.from_string(color_hex)
            colored += 1

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    prs.save(output_path)
    print(f"Saved colored PPTX to: {output_path}")
    print(f"Tiles colored: {colored}")


# ═══════════════════════════════════════════════════════════════════════════════
# AGENT RUNTIME: In-memory slide-7 coloring (called from generate_qbr_ppt)
# ═══════════════════════════════════════════════════════════════════════════════

def apply_slide7_colors_from_bq(
    prs: Presentation,
    customer_name: str,
    bq_account_data: Optional[dict] = None,
) -> int:
    """Apply slide-7 colors from preloaded entitlement + heat data.

    This function is called inside generate_qbr_ppt() after text replacement and
    before saving to GCS. It computes tile colors from preloaded `bq_account_data`
    and applies them directly to the already-loaded Presentation object.

    Args:
        prs: Already-loaded python-pptx Presentation object (mutated in place).
        customer_name: Customer name (kept for interface compatibility).

    Returns:
        Number of tiles colored on slide 7.
    """
    from pptx.dml.color import RGBColor

    preloaded_inputs = _build_slide7_inputs_from_bq_account_data(bq_account_data)
    if preloaded_inputs is None:
        print("[slide7] No preloaded bq_account_data — skipping coloring")
        return 0

    entitlement_sets, heat_map = preloaded_inputs
    print("[slide7] Using preloaded BigQuery data from read_account_data_from_bq")
    tile_colors = compute_tile_colors(entitlement_sets, heat_map)

    print(
        f"[slide7] Computed colors: {sum(1 for c in tile_colors.values() if c == COLOR_BLUE)} blue, "
        f"{sum(1 for c in tile_colors.values() if c == COLOR_PINK)} pink, "
        f"{sum(1 for c in tile_colors.values() if c == COLOR_GREEN)} green"
    )

    if len(prs.slides) < 7:
        print("[slide7] WARNING: Template has fewer than 7 slides — skipping")
        return 0

    slide = prs.slides[6]  # 0-indexed → slide 7

    # Column/row headers and legend labels — never colored
    skip_texts = {
        "coupa solution footprint", "coupa ai",
        "contract management", "supply chain collaboration",
        "supply chain design & planning", "procurement",
        "invoice", "expense", "pay", "suppliers & 3rd party risk",
        "strategic sourcing", "platform & ecosystem",
        "treasury management", "spend analysis",
        "current entitlements", "unused or underused", "expansion opportunity",
    }

    colored = 0
    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue
        raw_text = shape.text_frame.text.strip()
        norm = re.sub(r"\s+", " ", raw_text).strip().lower()
        if not norm or norm in skip_texts:
            continue
        if "\u00a9" in raw_text or "coupa software" in norm:
            continue
        color_hex = tile_colors.get(norm)
        if color_hex:
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor.from_string(color_hex)
            colored += 1

    print(f"[slide7] Applied fill to {colored} tile(s)")
    return colored


