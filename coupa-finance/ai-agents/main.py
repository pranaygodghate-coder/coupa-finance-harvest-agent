from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from agent_access import get_client_agent_access
import os

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Or specify domains: ["https://yourdomain.com"]
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def health_check():
    return {"status": "healthy"}

@app.get("/agent-access/{client_name}")
def agent_access(client_name: str):
    return get_client_agent_access(client_name)

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run(app, host="0.0.0.0", port=port)