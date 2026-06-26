"""UBP Conversion Agent - Deterministic, schema-validated Usage-Based Pricing sales play.

WHY THIS SHAPE (fast AND deterministic):
=======================================
ADK cannot safely put `output_schema` and `tools` on the SAME agent for Vertex AI
+ Gemini 2.x. In that case basic.py attaches the response_schema (constrained JSON
decoding) AND the tools to every request (can_use_output_schema_with_tools() in
adk/utils/output_schema_utils.py returns True), and the safer set_model_response
workaround in _output_schema_processor.py is SKIPPED. The result is redundant
tool-call loops and an intermittent EMPTY final completion
(observed: ~59s generation, 0 chars -> "Agent returned empty response").

A naive two-stage "always reformat" pipeline fixes correctness but regenerates the
full ~14k-char report twice (~+35s). Since Stage 1 already produces schema-valid
JSON almost every time, we VALIDATE instead of always regenerating:

  Stage 1 — ubp_data_agent  (tools, NO output_schema)
    Calls read_account_pricing_from_bq + read_ubp_reference_data in parallel and
    produces the complete DRAFT report. Saved to session state via `output_key`.

  Stage 2 — ubp_validate_agent  (custom BaseAgent, NO LLM on the happy path)
    Validates the Stage 1 draft against UBPConversionOutput with Pydantic.
      * VALID  -> re-emits the canonical, validated JSON. No second LLM call,
                  so latency stays at single-generation cost. (Common case.)
      * INVALID -> delegates to ubp_format_agent (output_schema, NO tools) which
                  re-emits the draft under native constrained decoding. Only this
                  rare path pays for a second generation.

  root_agent = SequentialAgent(ubp_data_agent -> ubp_validate_agent)
    Named "ubp_conversion_agent" so the orchestrator routes to it unchanged.

This keeps the deterministic, Pydantic-guaranteed contract WITHOUT paying the
second-generation tax on every request.

OUTPUT (UBPConversionOutput Pydantic model):
- metadata, keyMetrics, customerArchetype, estimatedUBPPricing, composePackage,
  salesPlays, promotionsAvailable, aeTalkTrack, objectionHandling, openQuestions.
"""

import logging
from typing import AsyncGenerator

from dotenv import load_dotenv
import os

# Load .env
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path if os.path.exists(_env_path) else os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.agents.llm_agent import Agent
from google.adk.agents.sequential_agent import SequentialAgent
from google.adk.events.event import Event
from google.genai import types
from pydantic import ValidationError

from .prompts import UBP_CONVERSION_AGENT_PROMPT, UBP_FORMAT_AGENT_PROMPT
from .schemas import UBPConversionOutput
from .tools.ubp_tool_big_quey import read_account_pricing_from_bq
from .tools.ubp_file_reader import read_ubp_reference_data

logger = logging.getLogger(__name__)

UBP_CONVERSION_TOOLS = [read_account_pricing_from_bq, read_ubp_reference_data]

_AGENT_MODEL = os.environ.get("AGENT_MODEL", "gemini-2.5-flash")

# Session-state key that carries the Stage 1 draft into Stage 2
# (also referenced as {ubp_draft_report} in UBP_FORMAT_AGENT_PROMPT).
_DRAFT_STATE_KEY = "ubp_draft_report"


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


# ── Stage 1: gather data + build the draft report (tools, NO output_schema) ──
ubp_data_agent = Agent(
    name="ubp_data_agent",
    model=_AGENT_MODEL,
    description="Stage 1 of UBP conversion: gathers BigQuery pricing + UBP reference docs and drafts the report.",
    instruction=UBP_CONVERSION_AGENT_PROMPT,
    tools=UBP_CONVERSION_TOOLS,
    output_key=_DRAFT_STATE_KEY,
)

# ── Repair agent (slow path only): enforce the schema via constrained decoding ─
# output_schema + NO tools => ADK takes the SAFE branch in basic.py
# (set_output_schema -> native constrained decoding). output_key makes ADK run
# UBPConversionOutput.model_validate_json at runtime, so it fails CLOSED.
ubp_format_agent = Agent(
    name="ubp_format_agent",
    model=_AGENT_MODEL,
    description="Repair stage: re-emits the draft as schema-validated UBPConversionOutput JSON.",
    instruction=UBP_FORMAT_AGENT_PROMPT,
    output_schema=UBPConversionOutput,
    output_key="ubp_final_output",
)


class UBPValidateAgent(BaseAgent):
    """Validates the Stage 1 draft; only invokes the LLM repair agent on failure.

    Happy path (draft already valid): re-emits canonical Pydantic JSON with NO LLM
    call. Failure path: delegates to the single sub-agent (ubp_format_agent) which
    regenerates the report under schema-constrained decoding.
    """

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        draft = ctx.session.state.get(_DRAFT_STATE_KEY, "") or ""
        candidate = _extract_json_block(draft)

        try:
            validated = UBPConversionOutput.model_validate_json(candidate)
        except ValidationError as exc:
            errs = exc.errors()
            brief = [
                {"loc": e.get("loc"), "type": e.get("type")} for e in errs[:8]
            ]
            logger.warning(
                "UBP draft failed schema validation (%d error(s)); running repair "
                "agent. Errors: %s",
                len(errs),
                brief,
            )
            repair_agent = self.sub_agents[0] if self.sub_agents else None
            if repair_agent is not None:
                async for event in repair_agent.run_async(ctx):
                    yield event
            return

        # Happy path: emit the canonical, schema-validated JSON without an LLM call.
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=types.Content(
                role="model",
                parts=[types.Part(text=validated.model_dump_json(exclude_none=True))],
            ),
        )


ubp_validate_agent = UBPValidateAgent(
    name="ubp_validate_agent",
    description="Stage 2 of UBP conversion: validates the draft and repairs only if it fails schema validation.",
    sub_agents=[ubp_format_agent],
)

# ── Public agent the orchestrator routes to (same name/description as before) ─
root_agent = SequentialAgent(
    name="ubp_conversion_agent",
    description="Generates UBP CONVERSION sales play with deterministic BigQuery pricing/archetype output and AI-generated narrative sections, returned as schema-validated JSON. Combines BigQuery pricing data with document analysis. Use this agent when user asks for 'UBP conversion', 'usage-based pricing', 'UBP', 'pricing conversion', 'sales play', 'UBP pricing', or 'deal desk'.",
    sub_agents=[ubp_data_agent, ubp_validate_agent],
)
