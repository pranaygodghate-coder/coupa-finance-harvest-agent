"""
Product Portfolio API - FastAPI service for Coupa product portfolio analysis.
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from product_portfolio import get_client_product_portfolio, list_all_clients
import os

app = FastAPI(
    title="Product Portfolio API",
    description="Analyzes Coupa product portfolio and categorizes by health status",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def health_check():
    """Health check endpoint."""
    return {"status": "healthy", "service": "product-portfolio"}


@app.get("/clients")
def get_clients():
    """List all available clients."""
    try:
        return {"clients": list_all_clients()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/product-portfolio/{client_name}")
def get_portfolio(client_name: str):
    """
    Get product portfolio for a client categorized by heat level.
    
    - **Successful** → OWNED & PERFORMING (green)
    - **Concerned** → OWNED BUT CONCERNED / UNDERUSED (orange)
    - **At Risk** → NOT OWNED — UPSELL / CROSS-SELL (gray)
    
    Args:
        client_name: Client name to search for (partial match supported)
    
    Returns:
        Product portfolio with health categorization
    """
    try:
        result = get_client_product_portfolio(client_name)
        if result["summary"]["totalProducts"] == 0:
            raise HTTPException(
                status_code=404,
                detail=f"No products found for client: {client_name}"
            )
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8081))
    uvicorn.run(app, host="0.0.0.0", port=port)