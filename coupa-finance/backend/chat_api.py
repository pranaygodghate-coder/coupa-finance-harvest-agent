"""
Orchestrator Agent - Chat API
=============================
API endpoint to interact with the deployed orchestrator agent.
Returns JSON output from sub-agents (executive_summary, action_plan, whitespace_and_risks).
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
from datetime import datetime
import os
import json
import asyncio
from concurrent.futures import ThreadPoolExecutor

import vertexai
from vertexai import agent_engines
from dotenv import load_dotenv
import google.auth

from google.cloud import bigquery
from google.api_core.exceptions import GoogleAPIError

load_dotenv()

# ============================================
# Configuration
# ============================================

GOOGLE_CLOUD_PROJECT = os.getenv("GCP_PROJECT_ID")
GOOGLE_CLOUD_LOCATION = os.getenv("GCP_REGION")
DATASET_ID = os.getenv("DATASET_ID_COUPA_FINANCE")

# UPDATE THIS with your deployed agent's resource name from deploy.py output
AGENT_ENGINE_URL = os.getenv("AGENT_ENGINE_URL")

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

# Reusable BigQuery client (singleton)
_bq_client = None

def get_bq_client():
    """Get or create a reusable BigQuery client"""
    global _bq_client
    if _bq_client is None:
        _bq_client = bigquery.Client(project=GOOGLE_CLOUD_PROJECT)
    return _bq_client

# ============================================
# FastAPI App
# ============================================

app = FastAPI(
    title="Orchestrator Agent API",
    description="API to interact with the Coupa Finance Orchestrator Agent",
    docs_url="/docs"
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


def call_agent_sync(user_id: str, session_id: str, message: str) -> str:
    """
    Call agent using stream_query and collect all responses.
    Runs in thread pool to handle streaming properly.
    """
    response_text = ""
    all_texts = []
    try:
        for event in remote_agent.stream_query(
            user_id=user_id,
            session_id=session_id,
            message=message,
        ):
            print(f"[DEBUG] Event type: {type(event)}")
            print(f"[DEBUG] Event: {event}")
            
            # Handle different event formats
            if isinstance(event, dict):
                # Try nested content.parts structure
                content = event.get("content", {})
                if isinstance(content, dict):
                    parts = content.get("parts", [])
                    for part in parts:
                        if isinstance(part, dict) and "text" in part:
                            text = part.get("text", "").strip()
                            if text:
                                all_texts.append(text)
                
                # Try direct text field
                if "text" in event:
                    text = event.get("text", "").strip()
                    if text:
                        all_texts.append(text)
                
                # Try response field (some agents use this)
                if "response" in event:
                    text = str(event.get("response", "")).strip()
                    if text:
                        all_texts.append(text)
            
            # Handle string events directly
            elif isinstance(event, str) and event.strip():
                all_texts.append(event.strip())
            
            # Handle objects with text attribute
            elif hasattr(event, 'text'):
                text = str(event.text).strip()
                if text:
                    all_texts.append(text)
            elif hasattr(event, 'content'):
                content = event.content
                if hasattr(content, 'parts'):
                    for part in content.parts:
                        if hasattr(part, 'text') and part.text:
                            all_texts.append(part.text.strip())
                elif isinstance(content, str) and content.strip():
                    all_texts.append(content.strip())
                    
        print(f"[DEBUG] All collected texts: {all_texts}")
        
        # Use the last non-empty text (typically the final response)
        if all_texts:
            response_text = all_texts[-1]
            
    except Exception as e:
        print(f"[ERROR] stream_query failed: {e}")
        import traceback
        traceback.print_exc()
        raise
    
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
    try:
        print(f"[INFO] Received prompt: {request.prompt[:100]}...")
        
        # Create session if not provided
        session_id = request.session_id
        if not session_id:
            print("[INFO] Creating new session...")
            session = remote_agent.create_session(user_id=request.user_id)
            session_id = session["id"]
            print(f"[INFO] Session created: {session_id}")

        # Detect expected agent type
        agent_type = detect_agent_type(request.prompt)
        print(f"[INFO] Expected agent: {agent_type}")

        # Call agent
        print("[INFO] Calling orchestrator agent...")
        loop = asyncio.get_event_loop()
        response_text = await loop.run_in_executor(
            executor,
            call_agent_sync,
            request.user_id,
            session_id,
            request.prompt
        )
        
        if not response_text:
            raise HTTPException(status_code=500, detail="Agent returned empty response")
        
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

@app.get("/clients")
async def list_clients() -> list:
    """List all available clients from BigQuery"""
    try:
        if not GOOGLE_CLOUD_PROJECT or not DATASET_ID:
            raise HTTPException(
                status_code=500,
                detail="Missing GCP_PROJECT_ID or DATASET_ID_COUPA_FINANCE environment variables"
            )
        
        client = get_bq_client()
        query = f"""
            SELECT DISTINCT SF_ACCT_NAME AS account_name, SF_ACCT_ID
            FROM `{GOOGLE_CLOUD_PROJECT}.{DATASET_ID}.header_data`
            ORDER BY SF_ACCT_NAME
        """
        
        # Add timeout to prevent hanging
        job_config = bigquery.QueryJobConfig(
            maximum_bytes_billed=10 * 1024 * 1024 * 1024  # 10GB limit
        )
        
        query_job = client.query(query, job_config=job_config, timeout=30)
        results = query_job.result(timeout=60)
        
        return [dict(row) for row in results]
    
    except GoogleAPIError as e:
        print(f"[ERROR] BigQuery error in /clients: {e}")
        raise HTTPException(status_code=503, detail=f"Database temporarily unavailable: {str(e)}")
    except TimeoutError:
        print("[ERROR] BigQuery timeout in /clients")
        raise HTTPException(status_code=504, detail="Database query timed out")
    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] Unexpected error in /clients: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
        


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
    print(f"Docs:  http://localhost:8080/docs")
    print(f"{'='*60}\n")
    
    # Disable reload on Windows to avoid multiprocessing issues
    uvicorn.run("chat_api:app", host="0.0.0.0", port=8080, reload=False)
