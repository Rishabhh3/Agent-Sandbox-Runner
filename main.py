from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from runner import (
    DEFAULT_MEMORY_MB,
    MAX_CODE_CHARS,
    MEMORY_MB_RANGE,
    TIMEOUT_S_RANGE,
    SandboxBusy,
    run_code,
    start_pool,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    start_pool()  # warm containers before the first request, not on it
    yield


app = FastAPI(title="Agent Sandbox Runner", lifespan=lifespan)


class RunRequest(BaseModel):
    code: str = Field(max_length=MAX_CODE_CHARS)
    timeout_s: int = Field(default=5, ge=TIMEOUT_S_RANGE[0], le=TIMEOUT_S_RANGE[1])
    memory_mb: int = Field(default=DEFAULT_MEMORY_MB, ge=MEMORY_MB_RANGE[0], le=MEMORY_MB_RANGE[1])


class RunResponse(BaseModel):
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    truncated: bool


# Note: this is a normal `def`, not `async def`. FastAPI runs sync endpoints in a
# threadpool, so the blocking Docker calls don't stall the event loop.
@app.post("/run", response_model=RunResponse)
def run(req: RunRequest) -> RunResponse:
    try:
        result = run_code(req.code, timeout_s=req.timeout_s, memory_mb=req.memory_mb)
    except SandboxBusy as e:
        raise HTTPException(status_code=503, detail=str(e), headers={"Retry-After": "5"})
    return RunResponse(**result.__dict__)


@app.get("/health")
def health() -> dict:
    return {"ok": True}
