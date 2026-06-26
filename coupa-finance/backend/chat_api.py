"""
Orchestrator Agent - Chat API
=============================
API endpoint to interact with the deployed orchestrator agent.
Returns JSON output from sub-agents (executive_summary, action_plan, whitespace_and_risks).
"""

from pathlib import Path
from dotenv import load_dotenv

# Load .env from parent directory (project root) BEFORE other imports
# that read env vars at module load time (e.g., agent_metrics)
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import Optional
from datetime import datetime
import os
import json
import asyncio
import io
import re
import time
from concurrent.futures import ThreadPoolExecutor

import vertexai
from vertexai import agent_engines
import google.auth

from google.cloud import bigquery

# Optional, fully-removable per-run metrics logging (gated by METRICS_LOGGING).
from agent_metrics import log_agent_run, extract_turn_usage

# ============================================
# Configuration
# ============================================

GOOGLE_CLOUD_PROJECT = os.getenv("GCP_PROJECT_ID")
GOOGLE_CLOUD_LOCATION = os.getenv("GCP_REGION")
DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE")
# UPDATE THIS with your deployed agent's resource name from deploy.py output
# AGENT_ENGINE_URL = os.getenv(
#     "AGENT_ENGINE_URL",
#     "projects/929247072967/locations/us-central1/reasoningEngines/4247675651621912576"
# )


# Previous engine (v2) — kept for reference / quick rollback:
# AGENT_ENGINE_URL = os.getenv(
#     "AGENT_ENGINE_URL",
#     "projects/929247072967/locations/us-central1/reasoningEngines/5199324955694596096"
# )

# NEW engine (v3) created via deploy.py agent_engines.create()
AGENT_ENGINE_URL = os.getenv(
    "AGENT_ENGINE_URL"
)

# Initialize Vertex AI
credentials, _ = google.auth.default()
vertexai.init(
    project=GOOGLE_CLOUD_PROJECT,
    location=GOOGLE_CLOUD_LOCATION,
    credentials=credentials,
)

# Get deployed agent
remote_agent = agent_engines.get(AGENT_ENGINE_URL)

# Thread pool for running sync SDK methods
executor = ThreadPoolExecutor(max_workers=4)

# Number of attempts for a /query call. The ubp_conversion_agent (and other
# structured-output sub-agents) is non-deterministic: most runs end with a
# plain-text answer part, but occasionally the model takes a different
# reasoning path whose final turn yields no capturable answer text (a
# thought-only part or a finish_reason cutoff), producing an empty response.
# This is NOT a cold-cache/Vision timing issue — the GCS cache hit path does no
# extraction. Retrying with a fresh session reliably recovers (observed:
# attempt 1 empty -> attempt 2 returns full JSON).
MAX_QUERY_ATTEMPTS = int(os.getenv("MAX_QUERY_ATTEMPTS", "3"))

# ============================================
# FastAPI App
# ============================================

app = FastAPI(
    title="Orchestrator Agent API",
    description="API to interact with the Coupa Finance Orchestrator Agent",
    docs_url="/app/docs",
    openapi_url="/app/openapi.json",
    redoc_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

 

 
# ============================================
# Request/Response Models
# ============================================

class PromptRequest(BaseModel):
    """Request model for agent prompts"""
    prompt: str
    user_id: Optional[str] = "default-user"
    session_id: Optional[str] = None

class AgentResponse(BaseModel):
    """Response model containing JSON output from agent"""
    output: dict | str  # JSON output from sub-agent or text response
    session_id: str
    timestamp: str
    agent_type: Optional[str] = None  # Which sub-agent was used

# ============================================
# Helper Functions
# ============================================

def extract_json_from_response(text: str) -> dict | str:
    """
    Extract JSON from agent response text.
    Returns parsed JSON dict if found, otherwise returns raw text.
    """
    if not text:
        return text
    
    # Try to find JSON in the response
    import re
    
    # Look for JSON block in markdown code fence
    json_match = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', text)
    if json_match:
        try:
            return json.loads(json_match.group(1))
        except json.JSONDecodeError:
            pass
    
    # Try to parse entire text as JSON
    text_stripped = text.strip()
    if text_stripped.startswith('{') and text_stripped.endswith('}'):
        try:
            return json.loads(text_stripped)
        except json.JSONDecodeError:
            pass
    
    # Look for JSON object anywhere in text
    json_match = re.search(r'(\{[\s\S]*\})', text)
    if json_match:
        try:
            return json.loads(json_match.group(1))
        except json.JSONDecodeError:
            pass
    
    # Return raw text if no JSON found
    return text


def call_agent_sync(
    user_id: str,
    session_id: str,
    message: str,
    turns_out: Optional[list] = None,
) -> str:
    """
    Call agent using stream_query and collect all responses.
    Runs in thread pool to handle streaming properly.

    Captures the last non-empty NON-THOUGHT text part produced by the agent
    (thought/reasoning parts are logged but never returned as the answer).

    Emits a per-event diagnostic line (author, part kinds, finish_reason,
    errors) plus a per-call summary so an empty response can be explained from
    the server logs rather than guessed at. An empty result with MORE events
    than a successful run indicates the model took a different reasoning path
    whose final turn produced no answer text (e.g. a thought-only part or a
    finish_reason cutoff), not a truncated/timed-out stream.
    """
    response_text = ""
    event_count = 0
    last_author = None
    start = time.monotonic()
    last_event_at = start
    try:
        for event in remote_agent.stream_query(
            user_id=user_id,
            session_id=session_id,
            message=message,
        ):
            if not isinstance(event, dict):
                continue

            now = time.monotonic()
            since_prev = now - last_event_at
            since_start = now - start
            last_event_at = now

            event_count += 1
            author = event.get("author")
            last_author = author or last_author

            part_kinds = []
            content = event.get("content", {})
            if isinstance(content, dict):
                for part in content.get("parts", []):
                    if not isinstance(part, dict):
                        continue
                    is_thought = part.get("thought") is True
                    has_text = bool(part.get("text"))
                    if has_text:
                        if is_thought:
                            part_kinds.append("thought_text")
                        else:
                            part_kinds.append("text")
                            # Only real answer text becomes the response.
                            response_text = part["text"].strip()
                    elif is_thought:
                        part_kinds.append("thought")
                    if "function_call" in part:
                        fc = part.get("function_call") or {}
                        name = fc.get("name") if isinstance(fc, dict) else fc
                        part_kinds.append(f"function_call:{name}")
                    if "function_response" in part:
                        fr = part.get("function_response") or {}
                        name = fr.get("name") if isinstance(fr, dict) else "?"
                        part_kinds.append(f"function_response:{name}")

            # ADK events may carry the stop reason / errors at the top level.
            finish_reason = event.get("finish_reason")
            error_code = event.get("error_code")
            error_message = event.get("error_message")

            detail = (
                f"#{event_count} author={author} parts={part_kinds or ['<none>']} "
                f"(+{since_prev:.1f}s, t={since_start:.1f}s)"
            )
            if finish_reason:
                detail += f" finish_reason={finish_reason}"
            if error_code or error_message:
                detail += f" error={error_code}:{error_message}"
            print(f"[DEBUG] event {detail}")

            # Per-turn metrics (REMOVABLE): captured only when a sink list is
            # passed in. We log ONLY turns that carry real token numbers and
            # skip thought-only reasoning events (no useful numbers there).
            if turns_out is not None:
                usage = extract_turn_usage(event)
                is_thought_only = bool(part_kinds) and all(
                    k in ("thought", "thought_text") for k in part_kinds
                )
                if usage and not is_thought_only:
                    turns_out.append(
                        {
                            "turn_index": event_count,
                            "author": author,
                            "input_tokens": usage.get("input_tokens", 0),
                            "output_tokens": usage.get("output_tokens", 0),
                            "turn_seconds": round(since_prev, 3),
                        }
                    )
    except Exception as e:
        elapsed = time.monotonic() - start
        print(f"[ERROR] stream_query failed after {elapsed:.1f}s: {type(e).__name__}: {e}")
        raise

    total = time.monotonic() - start
    tail_wait = time.monotonic() - last_event_at
    print(
        f"[INFO] stream summary: events={event_count}, last_author={last_author}, "
        f"captured_chars={len(response_text)}, total={total:.1f}s, "
        f"wait_after_last_event={tail_wait:.1f}s"
    )
    return response_text


def detect_agent_type(prompt: str) -> str:
    """Detect which sub-agent will likely handle the request"""
    prompt_lower = prompt.lower()
    
    if any(word in prompt_lower for word in ["action", "plan", "tasks", "next steps", "priorities"]):
        return "action_plan_agent"
    elif any(word in prompt_lower for word in ["snapshot", "spend", "kpi", "value metrics", "capture rate", "value decomposition", "coupa pay"]):
        return "value_snapshot_agent"
    elif any(word in prompt_lower for word in ["portfolio", "products", "entitlements", "subscriptions", "upsell", "cross-sell"]):
        return "product_portfolio_agent"
    elif any(word in prompt_lower for word in ["ai agent", "coupa agent", "agent catalog", "agent studio", "coupa compose"]):
        return "ai_agents_agent"
    elif any(word in prompt_lower for word in ["usage over time", "usage trend", "trend data", "monthly savings", "adoption trend", "historical"]):
        return "usage_over_time_agent"
    elif any(word in prompt_lower for word in ["ubp", "usage-based pricing", "pricing conversion", "deal desk", "acv", "fasttrack"]):
        return "ubp_conversion_agent"
    elif any(word in prompt_lower for word in ["whitespace", "risk", "gaps", "opportunities", "threats"]):
        return "whitespace_and_risks_agent"
    elif any(word in prompt_lower for word in ["summary", "executive", "overview", "report", "dashboard"]):
        return "executive_summary_agent"
    else:
        return "orchestrator"

# ============================================
# API Endpoints
# ============================================

@app.post("/query", response_model=AgentResponse)
async def query_agent(request: PromptRequest):
    """
    Send a prompt to the orchestrator agent and get JSON output.
    
    Example prompts:
    - "Generate executive summary for Caseys"
    - "Need action plan for Progressive Dashboard"
    - "Show whitespace and risks for Tyson Foods"
    """
    session_id = None
    try:
        print(f"[INFO] Received prompt: {request.prompt[:100]}...")

        # Detect expected agent type (for response metadata only)
        agent_type = detect_agent_type(request.prompt)
        print(f"[INFO] Expected agent: {agent_type}")

        loop = asyncio.get_running_loop()
        response_text = ""
        run_turns: list = []
        run_total_time = 0.0

        # Retry loop. Each attempt uses a FRESH session: these /query calls are
        # one-shot report generations (not multi-turn chats), so a clean
        # first-turn session gives the most reliable behavior. If an attempt
        # comes back empty (the deployed agent occasionally ends a turn without
        # emitting the final answer text), we delete that session and retry with
        # a brand-new one, which reliably recovers.
        for attempt in range(1, MAX_QUERY_ATTEMPTS + 1):
            print(f"[INFO] Creating new session (attempt {attempt}/{MAX_QUERY_ATTEMPTS})...")
            session = remote_agent.create_session(user_id=request.user_id)
            session_id = session["id"]
            print(f"[INFO] Session created: {session_id}")

            print("[INFO] Calling orchestrator agent...")
            attempt_turns: list = []
            attempt_start = time.monotonic()
            response_text = await loop.run_in_executor(
                executor,
                call_agent_sync,
                request.user_id,
                session_id,
                request.prompt,
                attempt_turns,
            )
            # Keep the latest attempt's metrics (success OR final failure).
            run_turns = attempt_turns
            run_total_time = time.monotonic() - attempt_start

            if response_text:
                break

            print(
                f"[WARN] Empty response on attempt {attempt}/{MAX_QUERY_ATTEMPTS}. "
                "Cleaning up session and retrying..." if attempt < MAX_QUERY_ATTEMPTS
                else f"[WARN] Empty response on final attempt {attempt}/{MAX_QUERY_ATTEMPTS}."
            )
            # Clean up the failed session before the next attempt.
            try:
                remote_agent.delete_session(
                    user_id=request.user_id, session_id=session_id
                )
            except Exception as cleanup_err:
                print(f"[WARN] Failed to delete session {session_id}: {cleanup_err}")
            session_id = None

        # Log run metrics (REMOVABLE: no-op unless METRICS_LOGGING=1). Never raises.
        log_agent_run(
            session_id=session_id or "",
            prompt=request.prompt,
            approach="agent_engine_v2",
            turns=run_turns,
            total_time_seconds=run_total_time,
            success=bool(response_text),
        )

        if not response_text:
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Agent returned empty response after {MAX_QUERY_ATTEMPTS} attempts"
                ),
            )

        # Extract JSON from response
        output = extract_json_from_response(response_text)

        print(f"[INFO] Response received, JSON extracted: {isinstance(output, dict)}")

        return AgentResponse(
            output=output,
            session_id=session_id,
            timestamp=datetime.now().isoformat(),
            agent_type=agent_type
        )
    
    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] {type(e).__name__}: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        # Clean up the one-shot session so sessions don't accumulate and so the
        # session can never be reused for a (broken) second turn.
        if session_id:
            try:
                remote_agent.delete_session(
                    user_id=request.user_id, session_id=session_id
                )
            except Exception as cleanup_err:
                print(f"[WARN] Failed to delete session {session_id}: {cleanup_err}")

@app.post("/generate-ppt/{account_name}")
async def generate_ppt(account_name: str, user_id: Optional[str] = "default-user"):
    """
    Triggers PPT generation for the given account and streams the .pptx file
    back to the caller so the browser can download it directly.

    Flow:
      1. Create a new agent session.
      2. Ask the orchestrator to generate the QBR PowerPoint.
      3. Parse the GCS URI from the agent's SUCCESS response.
      4. Download the .pptx from GCS and stream it to the browser.
    """
    session_id = None
    try:
        session = remote_agent.create_session(user_id=user_id)
        session_id = session["id"]

        prompt = (
            f"Generate the QBR PowerPoint presentation for {account_name}. "
            "Collect all required data first, then call generate_qbr_ppt with the complete payload."
        )

        loop = asyncio.get_running_loop()
        response_text = await loop.run_in_executor(
            executor, call_agent_sync, user_id, session_id, prompt
        )

        if not response_text:
            raise HTTPException(status_code=500, detail="Agent returned an empty response.")

        # Pull the GCS URI out of the agent response: gs://bucket/ppt_outputs/file.pptx
        gcs_match = re.search(r"gs://[^\s]+\.pptx", response_text)
        if not gcs_match:
            raise HTTPException(
                status_code=500,
                detail=f"PPT generation failed or GCS path not found in response: {response_text}",
            )

        gcs_uri = gcs_match.group(0)  # e.g. gs://coupa-dashboard-outputs/ppt_outputs/foo.pptx
        path_without_scheme = gcs_uri[5:]
        bucket_name, blob_path = path_without_scheme.split("/", 1)
        filename = blob_path.split("/")[-1]

        from google.cloud import storage as gcs_storage
        gcs_client = gcs_storage.Client()
        blob = gcs_client.bucket(bucket_name).blob(blob_path)
        buffer = io.BytesIO()
        blob.download_to_file(buffer)
        buffer.seek(0)

        return StreamingResponse(
            buffer,
            media_type=(
                "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            ),
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if session_id:
            try:
                remote_agent.delete_session(user_id=user_id, session_id=session_id)
            except Exception as cleanup_err:
                print(f"[WARN] Failed to delete session {session_id}: {cleanup_err}")


@app.get("/clients")
async def list_client()->list:
    
    client=bigquery.Client(project=GOOGLE_CLOUD_PROJECT)
    query=f"""
           SELECT DISTINCT SF_ACCT_NAME AS account_name, SF_ACCT_ID
            FROM `{GOOGLE_CLOUD_PROJECT}.{DATASET_ID}.header_data`
            ORDER BY SF_ACCT_NAME """
    client_list=client.query(query).result()
    return [dict(row) for row in client_list]
    # for row in client_list:
        


# @app.post("/executive-summary/{account_name}")
# async def get_executive_summary(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get executive summary for an account"""
#     request = PromptRequest(
#         prompt=f"Generate executive summary for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/action-plan/{account_name}")
# async def get_action_plan(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get action plan for an account"""
#     request = PromptRequest(
#         prompt=f"Need action plan for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/whitespace-risks/{account_name}")
# async def get_whitespace_risks(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get whitespace and risks for an account"""
#     request = PromptRequest(
#         prompt=f"Show whitespace and risks for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/value-snapshot/{account_name}")
# async def get_value_snapshot(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get value snapshot for an account"""
#     request = PromptRequest(
#         prompt=f"Generate value snapshot for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/product-portfolio/{account_name}")
# async def get_product_portfolio(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get product portfolio for an account"""
#     request = PromptRequest(
#         prompt=f"Show product portfolio for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/ai-agents/{account_name}")
# async def get_ai_agents(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get AI agents catalog for an account"""
#     request = PromptRequest(
#         prompt=f"Show AI agents for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/usage-over-time/{account_name}")
# async def get_usage_over_time(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get usage trends over time for an account"""
#     request = PromptRequest(
#         prompt=f"Show usage over time for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


# @app.post("/ubp-conversion/{account_name}")
# async def get_ubp_conversion(account_name: str, user_id: Optional[str] = "default-user"):
#     """Shortcut endpoint to get UBP conversion sales play for an account"""
#     request = PromptRequest(
#         prompt=f"Show UBP conversion for {account_name}",
#         user_id=user_id
#     )
#     return await query_agent(request)


@app.get("/accounts")
async def list_accounts():
    """List available accounts (requires agent call)"""
    request = PromptRequest(prompt="List available accounts")
    response = await query_agent(request)
    return {"accounts": response.output}


@app.get("/health")
async def health():
    """Health check endpoint"""
    return {
        "status": "ok",
        "agent": AGENT_ENGINE_URL,
        "timestamp": datetime.now().isoformat()
    }


@app.get("/")
async def root():
    """API info"""
    return {
        "name": "Orchestrator Agent API",
        "version": "1.5.0",
        "endpoints": {
            "POST /query": "Send any prompt to the orchestrator",
                        "POST /generate-ppt/{account}": "Generate QBR PPT and download as .pptx file",
            "POST /executive-summary/{account}": "Get executive summary",
            "POST /action-plan/{account}": "Get action plan",
            "POST /whitespace-risks/{account}": "Get whitespace and risks",
            "POST /value-snapshot/{account}": "Get value snapshot with spend data, KPIs, and value decomposition",
            "POST /product-portfolio/{account}": "Get product portfolio with health status and upsell opportunities",
            "POST /ai-agents/{account}": "Get AI agents catalog by S2P category",
            "POST /usage-over-time/{account}": "Get usage trends over time with charts and adoption metrics",
            "POST /ubp-conversion/{account}": "Get UBP conversion sales play with pricing estimates",
            "GET /accounts": "List available accounts",
            "GET /health": "Health check",
            "GET /docs": "API documentation"
        }
    }

# ============================================
# Run Server
# ============================================

if __name__ == "__main__":
    import uvicorn
    
    print(f"\n{'='*60}")
    print("Orchestrator Agent API")
    print(f"{'='*60}")
    print(f"Agent: {AGENT_ENGINE_URL}")
    print(f"Docs:  http://localhost:8080/app/docs")
    print(f"{'='*60}\n")
    
    # Disable reload on Windows to avoid multiprocessing issues
    uvicorn.run("chat_api:app", host="0.0.0.0", port=8080, reload=False)
