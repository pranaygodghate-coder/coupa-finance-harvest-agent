from google.adk.agents.llm_agent import Agent
from orchestrator.prompt import ORCHESTRATOR_AGENT_PROMPT

from sub_agents.executive_summary.agent import root_agent as executive_summary_agent
from sub_agents.action_plan.agent import root_agent as action_plan_agent
from sub_agents.whitespace_and_risks.agent import root_agent as whitespace_and_risk_agent
from sub_agents.value_snapshot.agent import root_agent as value_snapshot_agent
from sub_agents.ubp_conversion.agent import root_agent as ubp_conversion_agent

from sub_agents.ppt_generator.agent import cvr_ppt_agent
root_agent = Agent(
    model='gemini-2.5-flash',
    name='orchestrator_agent',
    description='An orchestrator agent that calls other sub-agents to get ' \
    'information and then synthesizes the information to answer user questions.',
    instruction=ORCHESTRATOR_AGENT_PROMPT,
    sub_agents=[executive_summary_agent,cvr_ppt_agent, action_plan_agent, whitespace_and_risk_agent , ubp_conversion_agent]
)
