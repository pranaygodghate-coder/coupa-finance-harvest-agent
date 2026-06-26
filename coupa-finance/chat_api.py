"""
Executive Summary Agent - Simple Chat API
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
import google.auth.transport.requests

load_dotenv()

# ============================================
# Configuration
# ============================================

GOOGLE_CLOUD_PROJECT = "us-gcp-ame-con-3d2-npd-1"
GOOGLE_CLOUD_LOCATION = "us-central1"
AGENT_ENGINE_URL = "projects/929247072967/locations/us-central1/reasoningEngines/5548569431094853632"

# Initialize Vertex AI
credentials, _ = google.auth.default()
vertexai.init(
    project=GOOGLE_CLOUD_PROJECT,
    location=GOOGLE_CLOUD_LOCATION,
    credentials=credentials,
)

# Get agent for session management
remote_agent = agent_engines.get(AGENT_ENGINE_URL)

# Thread pool for running sync SDK methods
executor = ThreadPoolExecutor(max_workers=4)

# ============================================
# FastAPI App
# ============================================

app = FastAPI(title="Executive Summary Agent API", docs_url="/docs")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================
# Models
# ============================================

class ChatRequest(BaseModel):
    message: str
    user_id: Optional[str] = "default-user"
    session_id: Optional[str] = None

class ChatResponse(BaseModel):
    response: str
    session_id: str
    timestamp: str

# ============================================
# Helper function to call agent synchronously
# ============================================

def call_agent_sync(user_id: str, session_id: str, message: str) -> str:
    """
    Call agent using stream_query and collect all responses.
    Runs in thread pool to handle the streaming properly.
    """
    response_text = ""
    try:
        for event in remote_agent.stream_query(
            user_id=user_id,
            session_id=session_id,
            message=message,
        ):
            if isinstance(event, dict):
                content = event.get("content", {})
                if isinstance(content, dict):
                    parts = content.get("parts", [])
                    for part in parts:
                        if isinstance(part, dict) and "text" in part:
                            text = part.get("text", "").strip()
                            if text:
                                response_text = text
    except Exception as e:
        print(f"[ERROR] stream_query failed: {e}")
        raise
    
    return response_text

# ============================================
# Chat Endpoint
# ============================================

@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """Chat with the Executive Summary Agent"""
    try:
        print(f"[INFO] Received message: {request.message[:100]}")
        
        # Create session if needed
        session_id = request.session_id
        if not session_id:
            print("[INFO] Creating new session...")
            session = remote_agent.create_session(user_id=request.user_id)
            session_id = session["id"]
            print(f"[INFO] Session created: {session_id}")

        print("[INFO] Calling agent via stream_query...")
        
        # Run sync method in thread pool
        loop = asyncio.get_event_loop()
        response_text = await loop.run_in_executor(
            executor,
            call_agent_sync,
            request.user_id,
            session_id,
            request.message
        )
        
        if not response_text:
            response_text = "Agent returned empty response. Please try again."
        
        print(f"[INFO] Response: {response_text[:200]}...")
        
        return ChatResponse(
            response=response_text,
            session_id=session_id,
            timestamp=datetime.now().isoformat()
        )
    
    except Exception as e:
        print(f"[ERROR] {type(e).__name__}: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.now().isoformat()}

# ============================================
# Run
# ============================================

if __name__ == "__main__":
    import uvicorn
    print(f"\nAgent: {AGENT_ENGINE_URL}")
    print("Docs: http://localhost:8080/docs\n")
    uvicorn.run("chat_api:app", host="0.0.0.0", port=8080, reload=True)
