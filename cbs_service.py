"""HTTP API for the standalone CBS optimizer service."""
from fastapi import FastAPI, HTTPException

from oaas import (
    CBSWorkflowError,
    health_status,
    get_capabilities as optimizer_capabilities,
    optimize as run_optimization,
)
from optimizer_metadata import NAME, VERSION

app = FastAPI(title=NAME, version=VERSION)


@app.get("/health")
def health():
    return health_status()


@app.get("/capabilities")
def capabilities():
    return optimizer_capabilities()


@app.post("/optimize")
def optimize(payload: dict):
    try:
        return run_optimization(payload)
    except CBSWorkflowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
