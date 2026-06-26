"""Self-contained UBP generation for the section_api (big_query) service.

This package is the "section_api" approach (Approach B) for producing the UBP
CONVERSION sales play. It reuses the SAME building blocks as the agent-engine
flow, but assembles them with a SINGLE LLM call instead of a multi-turn
SequentialAgent, so it can be compared against approach="agent_engine_v2":

  - ubp_tool_big_query.read_account_pricing_from_bq  (deterministic BQ sections)
  - ubp_file_reader.read_ubp_reference_data          (Coupa methodology PDFs)
  - prompts.build_generation_prompt                  (reused section spec/rules)
  - models.UBPConversionOutput                       (same Pydantic contract)
  - agent_metrics.log_agent_run                      (same removable metrics table)

Public API:
    generate_ubp_section(account_name) -> dict
"""

from .ubp_generator import generate_ubp_section

__all__ = ["generate_ubp_section"]
