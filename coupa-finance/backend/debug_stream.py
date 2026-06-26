"""
Debug helper: dump every raw event from stream_query for one prompt.

Run:
    python .\debug_stream.py

Goal: see the exact shape of the events the orchestrator/ubp_conversion_agent
returns so we can understand why call_agent_sync() captures no text.
"""

import json
import os

import vertexai
from vertexai import agent_engines
from dotenv import load_dotenv
import google.auth

load_dotenv()

GOOGLE_CLOUD_PROJECT = os.getenv("GCP_PROJECT_ID")
GOOGLE_CLOUD_LOCATION = os.getenv("GCP_REGION")
AGENT_ENGINE_URL = os.getenv(
    "AGENT_ENGINE_URL")

PROMPT = "can you generate ubp data for Casey's General Stores Inc."
USER_ID = "debug-user"


def _short(obj, limit=600):
    s = json.dumps(obj, default=str)
    return s if len(s) <= limit else s[:limit] + f"... [truncated {len(s)} chars]"


def main():
    credentials, _ = google.auth.default()
    vertexai.init(
        project=GOOGLE_CLOUD_PROJECT,
        location=GOOGLE_CLOUD_LOCATION,
        credentials=credentials,
    )

    agent = agent_engines.get(AGENT_ENGINE_URL)
    session = agent.create_session(user_id=USER_ID)
    session_id = session["id"]
    print(f"Session: {session_id}\n{'='*70}")

    captured_text = ""
    event_count = 0

    try:
        for event in agent.stream_query(
            user_id=USER_ID,
            session_id=session_id,
            message=PROMPT,
        ):
            event_count += 1
            print(f"\n----- EVENT #{event_count} -----")
            print("type:", type(event).__name__)

            if isinstance(event, dict):
                print("top-level keys:", list(event.keys()))

                # Author / agent that produced this event (if present)
                if "author" in event:
                    print("author:", event.get("author"))

                content = event.get("content", {})
                if isinstance(content, dict):
                    parts = content.get("parts", [])
                    print(f"content.parts count: {len(parts)}")
                    for i, part in enumerate(parts):
                        if isinstance(part, dict):
                            print(f"  part[{i}] keys: {list(part.keys())}")
                            if "text" in part and part.get("text"):
                                snippet = part["text"][:200].replace("\n", " ")
                                print(f"  part[{i}].text[:200]: {snippet}")
                                captured_text = part["text"]
                            if "function_call" in part:
                                fc = part["function_call"]
                                name = fc.get("name") if isinstance(fc, dict) else fc
                                print(f"  part[{i}].function_call.name: {name}")
                            if "function_response" in part:
                                fr = part["function_response"]
                                name = fr.get("name") if isinstance(fr, dict) else "?"
                                print(f"  part[{i}].function_response.name: {name}")
                else:
                    print("content (non-dict):", _short(content))

                # Some ADK events carry the structured result elsewhere
                for k in ("actions", "error_code", "error_message", "finish_reason",
                          "turn_complete", "interrupted"):
                    if k in event and event.get(k):
                        print(f"{k}:", _short(event.get(k)))
            else:
                print("raw:", _short(event))
    finally:
        print(f"\n{'='*70}")
        print(f"Total events: {event_count}")
        print(f"Captured text length: {len(captured_text)}")
        if captured_text:
            print("Captured text (first 500 chars):")
            print(captured_text[:500])
        try:
            agent.delete_session(user_id=USER_ID, session_id=session_id)
        except Exception as e:
            print(f"[cleanup] failed to delete session: {e}")


if __name__ == "__main__":
    main()
