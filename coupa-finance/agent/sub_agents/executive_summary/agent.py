"""Executive Summary Agent - Outputs JSON only."""
from dotenv import load_dotenv
import os

# Load .env
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path if os.path.exists(_env_path) else os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

from google.adk.agents.llm_agent import Agent

from sub_agents.executive_summary.prompts import EXECUTIVE_SUMMARY_AGENT_PROMPT
from tools.file_reader import list_available_accounts, read_account_data

EXECUTIVE_SUMMARY_TOOLS = [list_available_accounts, read_account_data]

root_agent = Agent(
    name="executive_summary_agent",
    model="gemini-2.5-flash",
    description="Generates EXECUTIVE SUMMARIES with relationship health, concerns, value delivered, and adoption metrics. Use this agent when user asks for 'summary', 'executive summary', 'overview', or 'report'.",
    instruction=EXECUTIVE_SUMMARY_AGENT_PROMPT,
    tools=EXECUTIVE_SUMMARY_TOOLS,
)
