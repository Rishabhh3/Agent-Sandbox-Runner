"""
MCP front end for the sandbox runner.

Exposes `run_code` as an MCP tool so any MCP client (Claude Code, Claude
Desktop, an Agent SDK app, ...) can discover it, see its schema, and call it,
with no per-agent HTTP glue. It calls `runner.run_code` directly; the FastAPI
service in main.py is an independent front end over the same function.

    python mcp_server.py                      # stdio (default; launched by the client)
    python mcp_server.py --http --port 8001   # Streamable HTTP at http://127.0.0.1:8001/mcp

Never print to stdout in this process: under stdio, stdout is the protocol channel.
"""

import argparse
from typing import Annotated

import docker.errors
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from runner import (
    DEFAULT_MEMORY_MB,
    IMAGE,
    MAX_CODE_CHARS,
    MAX_OUTPUT_BYTES,
    MEMORY_MB_RANGE,
    TIMEOUT_S_RANGE,
    SandboxBusy,
    run_code,
    start_pool,
)

mcp = MCPServer(
    name="agent-sandbox-runner",
    instructions=(
        "Runs untrusted Python in a disposable, network-less Docker container. "
        "Use run_python to execute code and read its stdout/stderr/exit code."
    ),
)


class RunResult(BaseModel):
    stdout: str = Field(description="Captured standard output (UTF-8, possibly truncated).")
    stderr: str = Field(description="Captured standard error, including tracebacks.")
    exit_code: int = Field(description="Process exit code; 0 is success, -1 means killed on timeout, 137 usually means OOM-killed.")
    timed_out: bool = Field(description="True if the wall-clock limit was hit and the run was killed.")
    truncated: bool = Field(description=f"True if stdout or stderr exceeded {MAX_OUTPUT_BYTES // 1024} KiB and was cut.")


@mcp.tool(
    annotations=ToolAnnotations(
        title="Run Python in sandbox",
        read_only_hint=False,
        destructive_hint=False,   # cannot touch anything outside its own throwaway container
        idempotent_hint=False,    # user code may be nondeterministic
        open_world_hint=False,    # no network access
    ),
)
def run_python(
    code: Annotated[
        str,
        Field(max_length=MAX_CODE_CHARS, description="A complete Python 3.11 program. Print what you want to see."),
    ],
    timeout_s: Annotated[
        int,
        Field(ge=TIMEOUT_S_RANGE[0], le=TIMEOUT_S_RANGE[1], description="Wall-clock limit in seconds."),
    ] = 5,
    memory_mb: Annotated[
        int,
        Field(ge=MEMORY_MB_RANGE[0], le=MEMORY_MB_RANGE[1], description="Memory cap in MiB (no swap)."),
    ] = DEFAULT_MEMORY_MB,
) -> RunResult:
    """Execute a Python program in a fresh, isolated sandbox and return its output.

    Each call gets a brand-new container that is destroyed afterwards: no state
    carries over between calls, so send the whole program every time.

    Environment: Python 3.11 standard library only (no pip, no third-party
    packages), no network, no stdin, read-only filesystem except a 32 MB /tmp,
    non-root user, 0.5 CPU, max 64 processes. Results come from stdout/stderr,
    so print anything you need back. Leave memory_mb at its default unless you
    need more: default-memory calls start from a pre-warmed container and
    return several times faster.

    A non-zero exit code or a traceback in stderr is a normal result for you to
    read, not a tool failure.
    """
    try:
        result = run_code(code, timeout_s=timeout_s, memory_mb=memory_mb)
    except SandboxBusy as e:
        raise ToolError(f"Sandbox is at capacity ({e}). Wait a few seconds and call again.")
    except docker.errors.ImageNotFound:
        raise ToolError(
            f"Sandbox image {IMAGE!r} is not built on this host. "
            "Run: docker build -f Dockerfile.sandbox -t sandbox-python:latest ."
        )
    except docker.errors.DockerException as e:
        raise ToolError(f"Sandbox backend unavailable (is the Docker daemon running?): {e}")
    return RunResult(**result.__dict__)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8001, help="HTTP port (default: 8001)")
    args = parser.parse_args()
    start_pool()  # warm containers before the first call, not on it

    if args.http:
        mcp.run("streamable-http", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
