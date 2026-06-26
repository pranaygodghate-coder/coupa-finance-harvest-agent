"""Value Snapshot Agent - Outputs JSON with spend data, KPIs, and value decomposition."""
from dotenv import load_dotenv
import os

# Load .env
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path if os.path.exists(_env_path) else os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

from google.adk.agents.llm_agent import Agent

from sub_agents.value_snapshot.prompts import VALUE_SNAPSHOT_AGENT_PROMPT
from tools.file_reader import list_available_accounts, read_account_data

VALUE_SNAPSHOT_TOOLS = [list_available_accounts, read_account_data]

root_agent = Agent(
    name="value_snapshot_agent",
    model="gemini-2.5-flash",
    description="Generates VALUE SNAPSHOTS with spend data, KPIs, Coupa Pay performance, and value decomposition. Use this agent when user asks for 'value snapshot', 'spend data', 'value metrics', 'KPIs', 'value decomposition', or 'capture rate'.",
    instruction=VALUE_SNAPSHOT_AGENT_PROMPT,
    tools=VALUE_SNAPSHOT_TOOLS,
)
