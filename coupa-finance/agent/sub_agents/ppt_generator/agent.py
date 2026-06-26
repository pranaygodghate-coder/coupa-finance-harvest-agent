from dotenv import load_dotenv
import logging
import os
import sys
from pathlib import Path

# Load .env from the same directory as this file
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path)

# Normalize GOOGLE_APPLICATION_CREDENTIALS to absolute path (relative to this package)
_cred_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
if _cred_path and not os.path.isabs(_cred_path):
    _abs_cred_path = os.path.normpath(os.path.join(os.path.dirname(__file__), _cred_path))
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = _abs_cred_path

# Agent Imports
from google.adk.agents.llm_agent import Agent
from google.genai import types


from sub_agents.ppt_generator.prompts.prompts import CVR_PPT_GENERATOR_PROMPT


# User Defined Imports - Tools (Make sure your tools.py matches these names)
from tools.ppt_generator import generate_qbr_ppt, store_ppt_json
from tools.bq_account_reader import read_account_data_from_bq
from tools.token_tracker import track_token_usage


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

GEMINI_MULTIMODAL_MODEL = "gemini-2.5-pro" 
GEMINI_MODEL = "gemini-2.5-flash"  # Flash: faster + cheaper for this deterministic read->fill->upload task

# The PPT payload is now handed off via store_ppt_json (one JSON string) and
# generate_qbr_ppt only receives a short key, so the model never has to emit a
# 143-argument structured tool call. gemini-2.5-flash is used because this is a
# deterministic read -> fill -> upload task: it has far less thinking-budget
# contention than pro, so the large payload string completes reliably. We still
# pin a generous output budget and a bounded thinking budget so the single big
# store_ppt_json string is never truncated mid-argument (which ADK would
# silently drop -> the intermittent "fails in the middle" symptom).
_PPT_GENERATE_CONTENT_CONFIG = types.GenerateContentConfig(
    temperature=0.1,
    max_output_tokens=65535,
    thinking_config=types.ThinkingConfig(thinking_budget=8192),
)

cvr_ppt_agent = Agent(
    name="cvr_ppt_agent",
    model=GEMINI_MODEL,
    description="Generates QBR PowerPoint decks from CVR data. Use for PPT/QBR/PowerPoint generation requests.",
    instruction=CVR_PPT_GENERATOR_PROMPT,
    tools=[read_account_data_from_bq, store_ppt_json, generate_qbr_ppt],
    generate_content_config=_PPT_GENERATE_CONTENT_CONFIG,
    after_model_callback=track_token_usage,
)