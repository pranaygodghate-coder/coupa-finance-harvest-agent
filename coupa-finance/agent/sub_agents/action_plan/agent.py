"""Action Plan Agent - Outputs JSON only."""
from dotenv import load_dotenv
import os

# Load .env
_env_path = os.path.join(os.path.dirname(__file__), '.env')
load_dotenv(_env_path if os.path.exists(_env_path) else os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

from google.adk.agents.llm_agent import Agent

from sub_agents.action_plan.prompts import ACTION_PLAN_AGENT_PROMPT
from sub_agents.action_plan.tool_wrappers import ACTION_PLAN_TOOLS

root_agent = Agent(
    name="action_plan_agent",
    model="gemini-2.5-flash",
    description="Creates ACTION PLANS with prioritized tasks, next steps, and to-do items for customer accounts. Use this agent when user asks for 'action plan', 'actions', 'plan', 'next steps', or 'tasks'.",
    instruction=ACTION_PLAN_AGENT_PROMPT,
    tools=ACTION_PLAN_TOOLS,
)
