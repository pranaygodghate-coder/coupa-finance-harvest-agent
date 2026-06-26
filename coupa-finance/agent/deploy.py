"""
Deploy Orchestrator Agent to Vertex AI Agent Engine
===================================================
Deploys the main orchestrator agent with all sub-agents to Vertex AI.
"""
import vertexai
from orchestrator.agent import root_agent
from dotenv import load_dotenv
from vertexai.preview import reasoning_engines
from vertexai import agent_engines
import os
import traceback

load_dotenv()

# ==== Configuration ====
GOOGLE_CLOUD_PROJECT: str = os.getenv("GCP_PROJECT_ID","pro-dev-aicoe-harvest")
GOOGLE_CLOUD_LOCATION: str = os.getenv("GCP_REGION", "us-central1")
# Must be a valid existing bucket URI, e.g. gs://coupa-dashboard-outputs
STAGING_BUCKET_URL: str = os.getenv("STAGING_BUCKET_URL", "gs://coupa-agent-deployment-new")

if not STAGING_BUCKET_URL.startswith("gs://"):
    raise ValueError(
        "AGENT_STAGING_BUCKET must be a valid GCS URI starting with 'gs://', "
        f"got: {STAGING_BUCKET_URL}"
    )

vertexai.init(
    project=GOOGLE_CLOUD_PROJECT,
    location=GOOGLE_CLOUD_LOCATION,
    staging_bucket=STAGING_BUCKET_URL,
)

adk_app = reasoning_engines.AdkApp(
    agent=root_agent,
    enable_tracing=True,
)

# ==== Environment variables ====
env_vars = {
    "GENAI_USE_VERTEXAI": "TRUE",
    "LLM_MODEL": "gemini-2.5-flash",
    "BILLING_PROJECT": "pro-dev-aicoe-harvest",
    # BigQuery read configuration (consumed by tools/bq_account_reader.py).
    # These must be set here because the deployed Agent Engine runtime does
    # not load the local .env file.
    "GCP_PROJECT_ID": GOOGLE_CLOUD_PROJECT,
    "DATASET_ID_COUPA_FINANCE": os.getenv("DATASET_ID_COUPA_FINANCE", "coupa_finance_new"),
    # GCS bucket for account data files (used by tools/file_reader.py)
    "GCS_BUCKET_NAME": "coupa-harvest-finance-v2-new",
}

# ==== Deployment ====
try:
    remote_app = agent_engines.update(
        resource_name="projects/945151735487/locations/us-central1/reasoningEngines/9223220854005956608",
        agent_engine=adk_app,
        gcs_dir_name="coupa-orchestrator-agent-v2",
        requirements="./requirements.txt",
        extra_packages=[
            "./orchestrator",
            "./sub_agents",
            "./tools",
            "./pro-dev-aicoe-harvest-001b3c400d70.json"
        ],
        display_name="Coupa Finance Harvest new agent",
        env_vars=env_vars,
    )

    print(f"\n{'='*60}")
    print("Coupa Finance Harvest new agent deployed successfully!")
    print(f"{'='*60}")
    print(f"Resource name: {remote_app.resource_name}")
    print(f"\nTo use this agent:")
    print(f"  agent = agent_engines.get('{remote_app.resource_name}')")
    print(f"{'='*60}\n")
except Exception as e:
    print("\nDeployment failed.")
    print(f"Project: {GOOGLE_CLOUD_PROJECT}")
    print(f"Location: {GOOGLE_CLOUD_LOCATION}")
    print(f"Staging bucket: {STAGING_BUCKET_URL}")
    print("Check that the bucket exists and your account has Storage Object Admin access.")
    print(f"Error type: {type(e).__name__}")
    print(f"Error: {e}")
    print(traceback.format_exc())
    raise

# ==== For updating an existing deployment, uncomment below ====
# remote_app = agent_engines.update(
#     resource_name="projects/929247072967/locations/us-central1/reasoningEngines/<YOUR_ENGINE_ID>",
#     agent_engine=adk_app,
#     gcs_dir_name="coupa-orchestrator-agent-v2",
#     requirements="./requirements.txt",
#     extra_packages=[
#         "./orchestrator",
#         "./sub_agents",
#         "./tools",
#         "./data",
#     ],
#     display_name="Coupa Finance Orchestrator Agent v2",
#     env_vars=env_vars,
# )

 

# import vertexai
# import os
# import sys
# import re
# from pathlib import Path

# # Add the current directory to path so coupa_Agent package can be found
# REPO_ROOT = Path(__file__).resolve().parent
# sys.path.insert(0, str(REPO_ROOT))

# from orchestrator.agent import root_agent

# from vertexai import agent_engines
# from vertexai.agent_engines import AdkApp

# import google.auth
# from dotenv import load_dotenv

# load_dotenv()

# # Configuration
# project_id = os.environ.get("PROJECT", "us-gcp-ame-con-3d2-npd-1")
# location = os.environ.get("LOCATION", "us-central1")
# deployment_bucket = os.environ.get("DEPLOYMENT_BUCKET", "coupa_executive_summary_bucket")
# resource_name_raw = os.environ.get("COUPA_RESOURCE", "")
# resource_name_raw = os.environ.get(
#     "COUPA_RESOURCE",""
# )

# resource_name = (resource_name_raw or "").strip() or None

# def is_valid_resource_name(name: str) -> bool:
#     if not name:
#         return False
#     return re.match(
#         r"^projects/[^/]+/locations/[^/]+/(agentEngines|reasoningEngines)/[^/]+$",
#         name,
#     ) is not None
# # -----------------------------------------------------------------------

# credentials, _ = google.auth.default()
# vertexai.init(
#     project=project_id,
#     location=location,
#     staging_bucket=f"gs://{deployment_bucket}",
# )

# # GCS bucket for storing generated dashboards (accessible after deployment)
# gcs_output_bucket = os.environ.get("GCS_OUTPUT_BUCKET", "coupa-harvest-finance-v2")

# env_vars = {
#     "GOOGLE_GENAI_USE_VERTEXAI": "1",
#     "GOOGLE_PROJECT": project_id,
#     "GOOGLE_CLOUD_LOCATION": location,
#     "GCS_BUCKET_NAME": gcs_output_bucket,  
# }

# print(f"Environment variables: {list(env_vars.keys())}")

# # Create AdkApp with agent
# coupa_adk_app = AdkApp(
#     agent=root_agent,
#     enable_tracing=True,
# )

# deploy_kwargs = dict(
#     agent_engine=coupa_adk_app,
#     gcs_dir_name="coupa-consumer-dashboard-agent",
#     env_vars=env_vars,
#     extra_packages=[ "./orchestrator",
#         "./sub_agents",
#         "./tools"],
#     requirements="./requirements.txt",
#     display_name="coupa-consumer-dashboard-agent",
#     description="Coupa Consumer Dashboard Agent - Analyzes customer data to generate HTML dashboards and QBR PowerPoints",
# )

# if is_valid_resource_name(resource_name):
#     print(f"Valid COUPA_RESOURCE detected; updating: {resource_name}")
#     coupa_agent_app = agent_engines.update(resource_name=resource_name, **deploy_kwargs)
# else:
#     print(f"COUPA_RESOURCE missing/invalid ({resource_name_raw!r}); creating new engine")
#     coupa_agent_app = agent_engines.create(**deploy_kwargs)

# new_name = getattr(coupa_agent_app, "resource_name", None) or getattr(coupa_agent_app, "name", None)
# print(f"Deployment complete. resource_name={new_name}")
 