"""
Agent run metrics logging (REMOVABLE)
=====================================
Optional, fully self-contained BigQuery logger for per-run agent metrics
(turns, input/output token counts, per-turn time, total time).

Purpose: capture REAL metrics so we can compare the agent-engine flow
(approach="agent_engine_v2") against the section_api flow
(approach="section_api") and show the team lead why one is faster/cheaper.

Design goals (per request):
- It is a *trigger* that is trivial to remove. The whole feature is gated by the
  METRICS_LOGGING env var. With METRICS_LOGGING != "1" this module does nothing.
- It NEVER raises into the caller. Any BigQuery/credential error is swallowed and
  logged, so removing the table (or losing access) cannot break the API.
- It has no dependency on chat_api or section_api, so the same file can be copied
  into the section_api service later to log approach="section_api".

To stop logging in future: set METRICS_LOGGING=0 (or unset it), or delete the
single log_agent_run(...) call site. The application keeps working unchanged.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

# ── Configuration (all overridable via env) ──────────────────────────────────
_PROJECT = os.getenv("GCP_PROJECT_ID")
_DATASET = os.getenv("METRICS_DATASET")
_TABLE = os.getenv("METRICS_TABLE")
_TABLE_ID = os.getenv("METRICS_TABLE_ID", f"{_PROJECT}.{_DATASET}.{_TABLE}")


def metrics_enabled() -> bool:
    """True only when METRICS_LOGGING=1. The single switch that turns it all off."""
    return os.getenv("METRICS_LOGGING", "0") == "1"


# Lazily-created BigQuery client so importing this module is free when disabled.
_client = None


def _get_client():
    global _client
    if _client is None:
        from google.cloud import bigquery  # imported lazily / only when enabled

        _client = bigquery.Client(project=_PROJECT)
    return _client


def extract_turn_usage(event: dict) -> Optional[dict]:
    """
    Pull token usage from a single ADK stream_query event dict.

    Returns {"input_tokens", "output_tokens"} when the event carries
    usage_metadata (i.e. a model-generation turn), else None.
    """
    if not isinstance(event, dict):
        return None
    usage = event.get("usage_metadata") or event.get("usageMetadata")
    if not isinstance(usage, dict):
        return None
    in_tok = (
        usage.get("prompt_token_count")
        if usage.get("prompt_token_count") is not None
        else usage.get("promptTokenCount")
    )
    out_tok = (
        usage.get("candidates_token_count")
        if usage.get("candidates_token_count") is not None
        else usage.get("candidatesTokenCount")
    )
    return {
        "input_tokens": int(in_tok) if in_tok is not None else 0,
        "output_tokens": int(out_tok) if out_tok is not None else 0,
    }


def log_agent_run(
    *,
    session_id: str,
    prompt: str,
    approach: str,
    turns: Iterable[dict],
    total_time_seconds: float,
    success: bool,
) -> None:
    """
    Insert one row (with nested per-turn records) into the metrics table.

    No-op when METRICS_LOGGING != "1". Never raises — any failure is logged and
    swallowed so the request path is unaffected.

    `turns` is an iterable of dicts shaped like:
        {turn_index, author, input_tokens, output_tokens, turn_seconds}
    """
    if not metrics_enabled():
        return

    try:
        turn_rows = []
        total_in = 0
        total_out = 0
        for t in turns:
            in_tok = int(t.get("input_tokens") or 0)
            out_tok = int(t.get("output_tokens") or 0)
            total_in += in_tok
            total_out += out_tok
            turn_rows.append(
                {
                    "turn_index": int(t.get("turn_index") or 0),
                    "author": t.get("author"),
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "turn_seconds": float(t.get("turn_seconds") or 0.0),
                }
            )

        row: dict[str, Any] = {
            "run_id": str(uuid.uuid4()),
            "session_id": session_id or "",
            "approach": approach,
            "prompt": (prompt or "")[:1000],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "num_turns": len(turn_rows),
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_time_seconds": float(total_time_seconds or 0.0),
            "success": bool(success),
            "turns": turn_rows,
        }

        errors = _get_client().insert_rows_json(_TABLE_ID, [row])
        if errors:
            print(f"[WARN] agent_metrics insert returned errors: {errors}")
        else:
            print(
                f"[INFO] agent_metrics logged run: approach={approach} "
                f"turns={row['num_turns']} in_tok={total_in} out_tok={total_out} "
                f"total={row['total_time_seconds']:.1f}s success={success}"
            )
    except Exception as exc:  # never break the caller
        print(f"[WARN] agent_metrics logging skipped due to error: {type(exc).__name__}: {exc}")
