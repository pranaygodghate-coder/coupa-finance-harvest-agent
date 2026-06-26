"""UBP section (Approach B / section_api).

Generated live: deterministic BigQuery pricing + a single LLM assembly, instead
of reading pre-computed ubp_* columns. The heavy generation logic lives in the
self-contained ubp/ package; this module is just the section adapter so the
router stays uniform. Per-run metrics are captured inside generate_ubp_section
(ubp/ubp_generator.py -> ubp/agent_metrics.log_agent_run), gated by METRICS_LOGGING.
"""


def fetch(customer_name: str) -> dict:
    # Imported lazily so the heavy deps (vertexai, storage) only load when UBP is
    # actually requested, keeping the rest of the API importable without them.
    from ubp.ubp_generator import generate_ubp_section

    return generate_ubp_section(customer_name)
