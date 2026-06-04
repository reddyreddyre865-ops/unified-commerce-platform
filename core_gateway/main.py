"""
core_gateway/main.py
====================
Single entry point for all client requests.
Forwards requests to the correct microservice.
"""

import httpx
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import os

app = FastAPI(
    title="Unified Commerce Platform — API Gateway",
    version="1.0.0",
    description="Routes requests to User / Product / Order services",
)

# ─── CORS (allow frontend to call the API) ────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # In production: replace * with your domain
    allow_methods=["*"],
    allow_headers=["*"],
)

USER_SERVICE    = os.getenv("USER_SERVICE_URL",    "http://localhost:8001")
PRODUCT_SERVICE = os.getenv("PRODUCT_SERVICE_URL", "http://localhost:8002")
ORDER_SERVICE   = os.getenv("ORDER_SERVICE_URL",   "http://localhost:8003")

# ─── Route map: URL prefix → target service ───────────────────
ROUTES = {
    "/users":    USER_SERVICE,
    "/auth":     USER_SERVICE,
    "/products": PRODUCT_SERVICE,
    "/categories": PRODUCT_SERVICE,
    "/inventory": PRODUCT_SERVICE,
    "/orders":   ORDER_SERVICE,
    "/payments": ORDER_SERVICE,
    "/cart":     ORDER_SERVICE,
}


async def _proxy(request: Request, target_url: str) -> Response:
    """Forward a request to a downstream service and return its response."""
    async with httpx.AsyncClient(timeout=30) as client:
        # Build the forwarded URL
        url = target_url + str(request.url.path)
        if request.url.query:
            url += "?" + request.url.query

        body = await request.body()
        headers = dict(request.headers)
        headers.pop("host", None)   # Remove host header to avoid conflicts

        try:
            resp = await client.request(
                method=request.method,
                url=url,
                headers=headers,
                content=body,
            )
            return Response(
                content=resp.content,
                status_code=resp.status_code,
                headers=dict(resp.headers),
            )
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail=f"Service unavailable: {target_url}")


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def gateway(path: str, request: Request):
    """Main gateway handler — matches path prefix and proxies to service."""
    full_path = "/" + path

    for prefix, service_url in ROUTES.items():
        if full_path.startswith(prefix):
            return await _proxy(request, service_url)

    raise HTTPException(status_code=404, detail="Route not found in gateway")


@app.get("/health")
def health():
    return {"status": "gateway running", "services": list(ROUTES.keys())}

@app.get("/health")
def health():
    return {"status": "healthy"}