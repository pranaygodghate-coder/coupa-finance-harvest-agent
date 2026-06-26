"""Whitespace & Risks Agent - Outputs JSON only."""
from dotenv import load_dotenv
import os

# Load .env
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path if os.path.exists(_env_path) else os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

from google.adk.agents.llm_agent import Agent

from sub_agents.whitespace_and_risks.prompts import WHITESPACE_RISKS_AGENT_PROMPT
from sub_agents.whitespace_and_risks.tool_wrappers import WHITESPACE_RISKS_TOOLS

root_agent = Agent(
    name="whitespace_risks_agent",
    model="gemini-2.5-flash",
    description="Identifies WHITESPACE opportunities and RISKS for customer accounts. Use this agent when user asks for 'whitespace', 'risks', 'opportunities', 'gaps', or 'threats'.",
    instruction=WHITESPACE_RISKS_AGENT_PROMPT,
    tools=WHITESPACE_RISKS_TOOLS,
)
