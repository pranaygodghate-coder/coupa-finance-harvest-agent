import json
import os
import re
import uuid
from datetime import datetime

try:
    from google.cloud import storage
    GCS_AVAILABLE = True
except ImportError:
    GCS_AVAILABLE = False

def _upload_to_gcs(html_content: str, filename: str) -> str:
    """Upload HTML content to GCS bucket and return signed download URL."""
    if not GCS_AVAILABLE:
        return "GCS not available", None
    
    bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-dashboard-outputs")
    
    try:
        client = storage.Client()
        bucket = client.bucket(bucket_name)
        
        # Create a timestamped path for organization
        timestamp = datetime.now().strftime("%Y-%m-%d")
        blob_path = f"html_files/{timestamp}/{filename}"
        blob = bucket.blob(blob_path)
        
        # Upload with HTML content type
        blob.upload_from_string(html_content, content_type="text/html")
        
        gcs_uri = f"gs://{bucket_name}/{blob_path}"
        
        # Try signed URL → public URL → console link (in order of preference)
        download_url = None
        try:
            from datetime import timedelta
            download_url = blob.generate_signed_url(
                version="v4",
                expiration=timedelta(days=7),
                method="GET"
            )
        except Exception:
            try:
                blob.make_public()
                download_url = blob.public_url
            except Exception:
                # Uniform bucket-level access blocks per-object ACLs
                download_url = f"https://storage.cloud.google.com/{bucket_name}/{blob_path}"
        
        return gcs_uri, download_url
    except Exception as e:
        return f"GCS upload failed: {str(e)}", None


# In-memory store for dashboard JSON payloads
_SESSION_STORE: dict = {}
# In-memory store for computed Value Realized data
_VR_COMPUTED: dict = {}


def _fmt_dollar(val: float) -> str:
    """Format a number as a dollar string."""
    if val <= 0:
        return "$0"
    return f"${val:,.0f}"


def _fmt_days(val: float) -> str:
    """Format a number as a days reduction string."""
    if val <= 0:
        return "0 day reduction"
    return f"{val:.1f} day reduction"


def extract_vr_fields(
    total_po_spend: float = 0.0,
    freeform_po_pct: float = 0.0,
    invoice_savings: float = 0.0,
    invoice_cycle_time: float = 0.0,
    pr_to_po_cycle: float = 0.0,
    total_sourced_spend: float = 0.0,
    epd_captured: float = 0.0,
    vcard_volume: float = 0.0,
    onboarded_suppliers: int = 0,
    onboard_cycle_weeks: float = 0.0,
    sim_owned: bool = False,
    vcard_owned: bool = False,
    epd_owned: bool = True,
    platform_owned: bool = True,
    p2p_owned: bool = True,
    sourcing_owned: bool = True,
) -> str:
    """
    Compute Value Realized from raw extracted fields. Python applies all
    formulas deterministically. Call BEFORE store_dashboard_json — the
    computed values are auto-merged into the dashboard.

    Args:
        total_po_spend: Total PO spend through Coupa (dollars).
        freeform_po_pct: Free-form PO percentage (e.g. 57.73).
        invoice_savings: Invoice savings TTM (dollars).
        invoice_cycle_time: Current invoice cycle time (days).
        pr_to_po_cycle: Current PR-to-PO cycle time (days).
        total_sourced_spend: Total sourced spend (dollars).
        epd_captured: Early Pay Discount captured amount (dollars).
        vcard_volume: Virtual Card transaction volume (dollars).
        onboarded_suppliers: CY onboarded supplier count.
        onboard_cycle_weeks: Current onboard cycle time (weeks).
        sim_owned: Whether customer owns SIM/SRM module.
        vcard_owned: Whether customer owns Virtual Cards.
        epd_owned: Whether customer owns Early Pay Discounts.
        platform_owned: Whether customer owns Platform (Smart Intake).
        p2p_owned: Whether customer owns Procure to Pay.
        sourcing_owned: Whether customer owns Strategic Sourcing.

    Returns:
        str: Summary of computed values.
    """
    # Derived fields
    structured_po = total_po_spend * (1 - freeform_po_pct / 100)
    freeform_po = total_po_spend * (freeform_po_pct / 100)
    benchmark_on_contract = total_po_spend * 0.20
    benchmark_off_contract = total_po_spend * 0.80

    # Row 0: Virtual Cards — Vcard_volume × 0.02
    r0_val = vcard_volume * 0.02
    r0 = {"value": _fmt_dollar(r0_val), "owned": vcard_owned}

    # Row 1: InvoiceSmash — Sum(invoice savings)
    r1_val = invoice_savings
    r1 = {"value": _fmt_dollar(r1_val), "owned": True}

    # Row 2: Invoice Cycle Time — 18.3 − current (days reduction)
    r2_val = max(0, 18.3 - invoice_cycle_time)
    r2 = {"value": _fmt_days(r2_val), "owned": True}

    # Row 3: Early Pay Discounts — EPD captured amount
    r3_val = epd_captured
    r3 = {"value": _fmt_dollar(r3_val), "owned": epd_owned}

    # Row 4: Platform On-Contract Spend
    structured_excess = max(0, structured_po - benchmark_on_contract)
    freeform_excess = max(0, freeform_po - benchmark_off_contract)
    r4_val = structured_excess * 0.04 + freeform_excess * 0.04 * 0.5
    r4 = {"value": _fmt_dollar(r4_val), "owned": platform_owned}

    # Row 5: Platform PO Processing Efficiency — 6.5 − current (days)
    r5_val = max(0, 6.5 - pr_to_po_cycle)
    r5 = {"value": _fmt_days(r5_val), "owned": platform_owned}

    # Row 6: P2P On-Contract Spend (same formula as Row 4)
    r6 = {"value": _fmt_dollar(r4_val), "owned": p2p_owned}

    # Row 7: P2P PO Processing Efficiency (same as Row 5)
    r7 = {"value": _fmt_days(r5_val), "owned": p2p_owned}

    # Row 8: Sourcing Volume — DO NOT add to totalValue (subset of Row 9)
    sourced_pct = (total_sourced_spend / total_po_spend * 100) if total_po_spend > 0 else 0
    r8_val = max(0, (sourced_pct - 15)) * total_sourced_spend * 0.0004
    r8 = {"value": _fmt_dollar(r8_val), "owned": sourcing_owned}

    # Row 9: Total Sourcing Savings — sourced_spend × 0.04%
    r9_val = total_sourced_spend * 0.0004
    r9 = {"value": _fmt_dollar(r9_val), "owned": sourcing_owned}

    # Row 10: Supplier Onboarding Time
    benchmark_weeks = 5  # midpoint of 15-35 business days ≈ 3-7 weeks
    r10_val = max(0, onboarded_suppliers * (benchmark_weeks - onboard_cycle_weeks))
    r10 = {"value": f"{r10_val:.0f} weeks reduction" if r10_val > 0 else "N/A", "owned": sim_owned}

    rows = [r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10]

    # totalValue = sum of dollar rows, excluding Row 2,5,7 (days), Row 8 (subset), Row 10 (weeks)
    dollar_rows = [r0_val, r1_val, r3_val, r4_val, r4_val, r9_val]  # rows 0,1,3,4,6,9
    # Only count owned rows
    owned_flags = [vcard_owned, True, epd_owned, platform_owned, p2p_owned, sourcing_owned]
    total = sum(v for v, o in zip(dollar_rows, owned_flags) if o)

    vr_data = {"totalValue": _fmt_dollar(total), "rows": rows}
    _VR_COMPUTED["latest"] = vr_data

    return (
        f"Value Realized computed: {vr_data['totalValue']}. "
        f"11 rows calculated. This will be auto-merged into the dashboard — "
        f"do NOT include valueRealized in the main JSON."
    )



def _repair_json(raw: str) -> str:
    """Attempt to fix common LLM JSON errors before parsing."""
    s = raw.strip()
    # Remove markdown fences if present
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    # Remove trailing commas before } or ]
    s = re.sub(r",\s*([}\]])", r"\1", s)
    # Escape unescaped control characters inside strings
    s = s.replace("\t", "\\t")
    # Fix unescaped newlines (replace literal newlines not preceded by \)
    s = re.sub(r'(?<!\\)\n', '\\n', s)
    # Fix single quotes used as JSON quotes (only at key/value boundaries)
    # e.g. {'key': 'value'} → {"key": "value"}
    s = re.sub(r"(?<=[\[{,:])\s*'|'\s*(?=[:,\]}])", '"', s)
    return s


def store_dashboard_json(json_str: str) -> str:
    """
    Stores the dashboard JSON payload in memory and returns a short key.
    The model must pass JSON as a STRING, not a dict.
    Attempts auto-repair of common JSON errors before rejecting.

    Args:
        json_str: The complete dashboard JSON as a string.

    Returns:
        str: Short 8-character key to pass to generate_html_dashboard.
    """
    # First try as-is
    try:
        json_payload = json.loads(json_str)
        key = str(uuid.uuid4())[:8]
        _SESSION_STORE[key] = json_payload
        return key
    except json.JSONDecodeError:
        pass  # try repair

    # Attempt auto-repair
    try:
        repaired = _repair_json(json_str)
        json_payload = json.loads(repaired)
        key = str(uuid.uuid4())[:8]
        _SESSION_STORE[key] = json_payload
        return key
    except json.JSONDecodeError as e:
        # Provide context around the error position so the model can fix it
        pos = e.pos or 0
        start = max(0, pos - 60)
        end = min(len(json_str), pos + 60)
        snippet = json_str[start:end]
        return (
            f"ERROR: Invalid JSON at position {pos}: {e.msg}. "
            f"Context around error: ...{snippet}..."
        )
    except Exception as e:
        return f"ERROR storing JSON: {str(e)}"


def generate_html_dashboard(payload_key: str) -> str:
    """
    Generates a standalone HTML Dashboard from a stored JSON payload.
    Call store_dashboard_json FIRST to get the payload_key.

    Args:
        payload_key: The 8-character key returned by store_dashboard_json.

    Returns:
        str: Success message with output paths (local and GCS), or error message if generation fails.
    """
    json_payload = _SESSION_STORE.get(payload_key)
    if json_payload is None:
        try:
            json_payload = json.loads(payload_key)
        except Exception:
            return f"ERROR: Could not resolve payload_key '{payload_key[:50]}'. Call store_dashboard_json first."

    try:
        # 1. Define paths - use absolute path relative to this file's location
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        template_path = os.path.join(base_dir, "templates", "base_template.html")
        output_dir = os.path.join(base_dir, "output")

        # 1b. Auto-merge computed Value Realized data if available
        if _VR_COMPUTED.get("latest"):
            json_payload["valueRealized"] = _VR_COMPUTED.pop("latest")
        
        # Get company name for the filename (support both schema formats)
        company_name = (
            json_payload.get("hero", {}).get("companyName") or
            json_payload.get("qbr_metadata", {}).get("company_name") or
            "Client"
        )
        # Sanitize filename
        safe_company_name = "".join(c if c.isalnum() or c in (' ', '_', '-') else '_' for c in company_name)
        safe_company_name = safe_company_name.replace(" ", "_")
        output_filename = f"{safe_company_name}_Customer_Value_Dashboard.html"
        output_path = os.path.join(output_dir, output_filename)

        # 2. Read the Base HTML Template
        if not os.path.exists(template_path):
            return f"ERROR: Template file not found at {template_path}"
            
        with open(template_path, "r", encoding="utf-8") as f:
            html_content = f.read()

        # 3. Inject the JSON payload
        # Convert Python dict to formatted JSON string for embedding in HTML
        json_string = json.dumps(json_payload, indent=2, ensure_ascii=False)
        html_content = html_content.replace("{{ DASHBOARD_JSON_PAYLOAD }}", json_string)

        # 4. Ensure output folder exists and save the file locally
        os.makedirs(output_dir, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)

        # 5. Upload to GCS for cloud access
        gcs_uri, signed_url = _upload_to_gcs(html_content, output_filename)

        result = f"SUCCESS: HTML Dashboard generated!\n📁 Local: {output_path}"
        if signed_url:
            result += f"\n\n🔗 **DOWNLOAD LINK** (valid for 7 days):\n{signed_url}"
            result += f"\n\n☁️ GCS Location: {gcs_uri}"
        else:
            result += f"\n☁️ {gcs_uri}"
        
        return result
    
    except Exception as e:
        return f"ERROR generating HTML: {str(e)}"