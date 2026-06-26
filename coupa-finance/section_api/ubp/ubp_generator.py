"""UBP generation orchestrator for the section_api flow (Approach B).

Produces the UBP CONVERSION sales play with the SAME output contract as the
agent-engine flow, but using a SINGLE Gemini call (plus one repair retry only if
the draft fails Pydantic validation) instead of a multi-turn SequentialAgent.

Flow:
  1. Run the deterministic BigQuery tool + the UBP reference-doc reader IN PARALLEL.
  2. One Gemini call assembles all 9 sections into UBPConversionOutput JSON.
  3. Validate with Pydantic. If invalid, ONE repair call; validate again.
  4. Log per-run metrics (approach="section_api") into the removable metrics table.

Public API:
    generate_ubp_section(account_name, session_id="") -> dict
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from pydantic import ValidationError

from .ubp_tool_big_query import read_account_pricing_from_bq
from .ubp_file_reader import read_ubp_reference_data
from .prompts import build_generation_prompt, build_repair_prompt
from .models import UBPConversionOutput
from .agent_metrics import log_agent_run


_MODEL_NAME = (
    os.environ.get("UBP_MODEL")
    or os.environ.get("AGENT_MODEL")
    or os.environ.get("LLM_MODEL")
    or "gemini-2.5-flash"
)
_LOCATION = os.environ.get("GCP_REGION", "us-central1")


def _project() -> str | None:
    return os.environ.get("GCP_PROJECT_ID") or os.environ.get("GOOGLE_PROJECT")


def _extract_json_block(text: str) -> str:
    """Best-effort extraction of the JSON object from a model response."""
    t = (text or "").strip()
    if t.startswith("```"):
        nl = t.find("\n")
        t = t[nl + 1:] if nl != -1 else t
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
        t = t.strip()
    start = t.find("{")
    end = t.rfind("}")
    if start != -1 and end != -1 and end > start:
        return t[start: end + 1]
    return t


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gemini_call(prompt: str) -> tuple[str, int, int]:
    """Single Gemini generation. Returns (text, input_tokens, output_tokens)."""
    import vertexai
    from vertexai.generative_models import GenerativeModel

    project = _project()
    if project:
        vertexai.init(project=project, location=_LOCATION)

    model = GenerativeModel(_MODEL_NAME)
    resp = model.generate_content(
        prompt,
        generation_config={
            "temperature": 0.2,
            "max_output_tokens": 65536,
            "response_mime_type": "application/json",
        },
    )

    text = resp.text or ""
    usage = getattr(resp, "usage_metadata", None)
    in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
    return text, in_tok, out_tok


def _not_available_payload(account_name: str, message: str, status: str = "not-available") -> dict:
    """Schema-valid UBPConversionOutput when data is missing or generation failed."""
    empty_card = {"value": None, "source": "BigQuery", "hasData": False}
    payload = UBPConversionOutput(
        metadata={
            "accountName": account_name,
            "timestamp": _now_iso(),
            "source": "ubp_conversion_agent",
        },
        status=status,
        dataConfidence={"level": "low", "message": message},
        keyMetrics={
            "currentACV": {**empty_card, "unit": "$"},
            "estimatedP2PSum": {**empty_card, "unit": "$"},
            "customerTier": empty_card,
            "estUBPListACV": {**empty_card, "unit": "$"},
        },
        customerArchetype={"status": "not-identified", "statusMessage": message, "hasData": False},
        estimatedUBPPricing={
            "calculationMethod": "Not available — account data could not be resolved.",
            "pricingRows": [],
            "totals": {
                "totalEstListACV": 0.0,
                "total30Disc": 0.0,
                "total40Disc": 0.0,
                "total65Disc": 0.0,
            },
            "hasData": False,
        },
        composePackage={"tiers": [], "hasData": False},
        salesPlays={"plays": [], "hasData": False},
        promotionsAvailable={"promotions": [], "hasData": False},
        aeTalkTrack={"talkingPoints": [], "hasData": False},
        objectionHandling={"objections": [], "hasData": False},
        openQuestions={"questions": [], "hasData": False},
    )
    return payload.model_dump(exclude_none=True)


def generate_ubp_section(account_name: str, session_id: str = "") -> dict:
    """Generate the UBP CONVERSION section for `account_name` (section_api approach).

    Always returns a JSON-serializable dict shaped like UBPConversionOutput. Metrics
    are logged (when METRICS_LOGGING=1) with approach="section_api"; logging never
    affects the returned payload.
    """
    t_start = time.monotonic()
    turns: list[dict] = []
    success = False

    # ── Step 1: deterministic BQ + reference docs IN PARALLEL ─────────────────
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_bq = pool.submit(read_account_pricing_from_bq, account_name)
        f_ref = pool.submit(read_ubp_reference_data)
        bq_json = f_bq.result()
        ref_text = f_ref.result()

    # Account not found / BQ error → return a schema-valid not-available payload (no LLM call).
    if bq_json.lstrip().startswith("ERROR"):
        payload = _not_available_payload(account_name, bq_json.strip())
        log_agent_run(
            session_id=session_id,
            prompt=f"UBP conversion for {account_name}",
            approach="section_api",
            turns=turns,
            total_time_seconds=time.monotonic() - t_start,
            success=False,
        )
        return payload

    # ── Step 2: single Gemini call to assemble the report ─────────────────────
    gen_prompt = build_generation_prompt(account_name, bq_json, ref_text, _now_iso())
    t_turn = time.monotonic()
    draft, in_tok, out_tok = _gemini_call(gen_prompt)
    turns.append({
        "turn_index": 0,
        "author": "ubp_generate",
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "turn_seconds": round(time.monotonic() - t_turn, 3),
    })

    candidate = _extract_json_block(draft)
    payload: dict
    try:
        validated = UBPConversionOutput.model_validate_json(candidate)
        payload = validated.model_dump(exclude_none=True)
        success = True
    except ValidationError as exc:
        # ── Step 3: ONE repair retry (only on validation failure) ─────────────
        errs = exc.errors()
        brief = "; ".join(
            f"{'.'.join(str(p) for p in e.get('loc', []))}: {e.get('type')}"
            for e in errs[:12]
        )
        repair_prompt = build_repair_prompt(candidate, brief)
        t_turn = time.monotonic()
        repaired, in_tok2, out_tok2 = _gemini_call(repair_prompt)
        turns.append({
            "turn_index": 1,
            "author": "ubp_repair",
            "input_tokens": in_tok2,
            "output_tokens": out_tok2,
            "turn_seconds": round(time.monotonic() - t_turn, 3),
        })
        try:
            validated = UBPConversionOutput.model_validate_json(_extract_json_block(repaired))
            payload = validated.model_dump(exclude_none=True)
            success = True
        except ValidationError as exc2:
            payload = _not_available_payload(
                account_name,
                f"UBP draft failed schema validation after repair: {exc2.errors()[:3]}",
                status="partial",
            )
            success = False

    # ── Step 4: log metrics (removable; never raises) ─────────────────────────
    log_agent_run(
        session_id=session_id,
        prompt=f"UBP conversion for {account_name}",
        approach="section_api",
        turns=turns,
        total_time_seconds=time.monotonic() - t_start,
        success=success,
    )
    return payload
