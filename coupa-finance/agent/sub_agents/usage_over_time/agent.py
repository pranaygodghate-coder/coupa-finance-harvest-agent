"""Usage Over Time Agent - Outputs JSON with trend charts and adoption metrics."""
from dotenv import load_dotenv
import os

# Load .env
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path if os.path.exists(_env_path) else os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

from google.adk.agents.llm_agent import Agent

from sub_agents.usage_over_time.prompts import USAGE_OVER_TIME_AGENT_PROMPT
from tools.file_reader import list_available_accounts, read_account_data

USAGE_OVER_TIME_TOOLS = [list_available_accounts, read_account_data]

root_agent = Agent(
    name="usage_over_time_agent",
    model="gemini-2.5-flash",
    description="Generates USAGE OVER TIME trends with KPI charts, savings trends, and adoption metrics. Use this agent when user asks for 'usage over time', 'usage trends', 'trend data', 'monthly savings', 'adoption trends', or 'historical data'.",
    instruction=USAGE_OVER_TIME_AGENT_PROMPT,
    tools=USAGE_OVER_TIME_TOOLS,
)
