"""Per-session token consumption tracking for ADK agents.

Wire `track_token_usage` into any LlmAgent via `after_model_callback=track_token_usage`.
On every model response it reads the Gemini `usage_metadata`, logs the per-call
token counts, and accumulates running totals in session state under
`STATE_KEY_TOKEN_USAGE` so the full session total survives across turns (locally
and on Vertex AI Agent Engine).

Helpers:
- get_session_token_usage(state): read the accumulated totals from session state.
- format_token_usage(state): one-line human-readable summary.
"""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Session-state key holding the cumulative token usage dict for the session.
STATE_KEY_TOKEN_USAGE = "_token_usage"

_EMPTY_USAGE = {
    "prompt_tokens": 0,
    "candidates_tokens": 0,
    "thoughts_tokens": 0,
    "cached_tokens": 0,
    "total_tokens": 0,
    "model_calls": 0,
}


def _as_int(value: Any) -> int:
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _session_id(callback_context: Any) -> str:
    """Best-effort extraction of the session id from the callback context."""
    inv = getattr(callback_context, "_invocation_context", None)
    session = getattr(inv, "session", None)
    sid = getattr(session, "id", None)
    return str(sid) if sid else "unknown-session"


def track_token_usage(callback_context: Any, llm_response: Any) -> Optional[Any]:
    """ADK after_model_callback: log + accumulate token usage per session.

    Returns None so the original LlmResponse passes through unmodified.
    """
    usage = getattr(llm_response, "usage_metadata", None)
    if usage is None:
        return None

    prompt = _as_int(getattr(usage, "prompt_token_count", None))
    candidates = _as_int(getattr(usage, "candidates_token_count", None))
    thoughts = _as_int(getattr(usage, "thoughts_token_count", None))
    cached = _as_int(getattr(usage, "cached_content_token_count", None))
    total = _as_int(getattr(usage, "total_token_count", None))
    if total == 0:
        total = prompt + candidates + thoughts

    agent_name = getattr(callback_context, "agent_name", "unknown-agent")
    session_id = _session_id(callback_context)

    # Accumulate running totals in session state (persists across turns).
    try:
        state = callback_context.state
        running = dict(state.get(STATE_KEY_TOKEN_USAGE) or _EMPTY_USAGE)
        running["prompt_tokens"] = _as_int(running.get("prompt_tokens")) + prompt
        running["candidates_tokens"] = _as_int(running.get("candidates_tokens")) + candidates
        running["thoughts_tokens"] = _as_int(running.get("thoughts_tokens")) + thoughts
        running["cached_tokens"] = _as_int(running.get("cached_tokens")) + cached
        running["total_tokens"] = _as_int(running.get("total_tokens")) + total
        running["model_calls"] = _as_int(running.get("model_calls")) + 1
        state[STATE_KEY_TOKEN_USAGE] = running
    except Exception as exc:  # pragma: no cover - defensive, never break the turn
        logger.warning("Token usage accumulation failed: %s", exc)
        running = None

    session_total = running.get("total_tokens") if running else total
    logger.info(
        "TOKENS session=%s agent=%s call(prompt=%d candidates=%d thoughts=%d cached=%d total=%d) "
        "session_total=%s",
        session_id,
        agent_name,
        prompt,
        candidates,
        thoughts,
        cached,
        total,
        session_total,
    )
    return None


def get_session_token_usage(state: Any) -> dict:
    """Return the accumulated token usage dict for the session (zeros if none)."""
    try:
        return dict(state.get(STATE_KEY_TOKEN_USAGE) or _EMPTY_USAGE)
    except Exception:
        return dict(_EMPTY_USAGE)


def format_token_usage(state: Any) -> str:
    """One-line human-readable summary of the session's token usage."""
    u = get_session_token_usage(state)
    return (
        f"Session tokens — total={u['total_tokens']} "
        f"(prompt={u['prompt_tokens']}, output={u['candidates_tokens']}, "
        f"thinking={u['thoughts_tokens']}, cached={u['cached_tokens']}) "
        f"across {u['model_calls']} model call(s)"
    )
