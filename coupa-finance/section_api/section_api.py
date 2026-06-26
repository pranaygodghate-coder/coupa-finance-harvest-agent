"""QBR dashboard section API — thin router.

This module is intentionally SQL-free. It exposes a single endpoint that looks up
the requested section in the `sections` package registry and returns its payload.
All data access (queries, payload shaping, the live UBP generation) lives in the
per-section modules under `sections/`. To add a section, add a module there and
register it in `sections/__init__.py`.
"""

import os
import logging

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

from sections import REGISTRY

# Load .env FIRST so host/port and all section config can come from it.
load_dotenv()

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("section_api")

app = FastAPI()
# Add this CORS middleware

app.add_middleware(

    CORSMiddleware,

    allow_origins=["*"],  # or specify ["http://localhost:5173"]

    allow_credentials=True,

    allow_methods=["*"],

    allow_headers=["*"],
)


# ─────────────────────────────────────────────────────────────────────────────
# Endpoint
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/section")
async def get_section(
    customer_name: str = Query(..., description="Customer name to query"),
    section: str = Query(..., description="Section name (hero, value_snapshot, usage, whitespace, ubp, executive_summary, value_decomposition)")
) -> JSONResponse:
    """Fetch a single QBR dashboard section for a customer.

    Routing only: the matching handler in the `sections` registry does all data
    access and payload shaping. Handlers return a dict (200) or None (404).
    """
    handler = REGISTRY.get(section)
    if handler is None:
        return JSONResponse(status_code=400, content={"error": "Invalid section name"})

    try:
        payload = handler(customer_name)
    except Exception as exc:  # keep the API responsive in production
        logger.exception("Section '%s' failed for customer=%s", section, customer_name)
        return JSONResponse(
            status_code=500,
            content={"error": f"Failed to build section '{section}'", "detail": str(exc)},
        )

    if payload is None:
        return JSONResponse(status_code=404, content={"error": "Customer not found"})

    return JSONResponse(content=payload)


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app,
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8080")),
    )
