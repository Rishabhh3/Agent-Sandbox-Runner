"""
MCP front-end tests.

These drive the server through a real MCP client session (in-process), so they
check what an agent actually sees: the tool schema, structured results, and
error reporting. `run_code` is stubbed except in the final end-to-end test, so
the protocol tests run without Docker.
"""

import sys
from pathlib import Path

import anyio
import docker
import docker.errors
import pytest
from mcp import Client

sys.path.insert(0, str(Path(__file__).parent.parent))

import mcp_server  # noqa: E402
import runner  # noqa: E402
from runner import Result  # noqa: E402


def call(name: str, args: dict):
    async def go():
        async with Client(mcp_server.mcp) as c:
            return await c.call_tool(name, args)
    return anyio.run(go)


def list_tools():
    async def go():
        async with Client(mcp_server.mcp) as c:
            return (await c.list_tools()).tools
    return anyio.run(go)


def test_tool_is_discoverable_with_bounded_schema():
    (tool,) = list_tools()
    assert tool.name == "run_python"
    props = tool.input_schema["properties"]
    assert tool.input_schema["required"] == ["code"]
    assert (props["timeout_s"]["minimum"], props["timeout_s"]["maximum"]) == (1, 30)
    assert (props["memory_mb"]["minimum"], props["memory_mb"]["maximum"]) == (64, 1024)
    assert props["code"]["maxLength"] == 1_000_000
    assert set(tool.output_schema["properties"]) == {"stdout", "stderr", "exit_code", "timed_out", "truncated"}
    assert tool.annotations.open_world_hint is False


def test_result_is_structured(monkeypatch):
    seen = {}

    def fake_run_code(code, timeout_s, memory_mb):
        seen.update(code=code, timeout_s=timeout_s, memory_mb=memory_mb)
        return Result(stdout="5050\n", stderr="", exit_code=0, timed_out=False, truncated=False)

    monkeypatch.setattr(mcp_server, "run_code", fake_run_code)
    r = call("run_python", {"code": "print(sum(range(101)))"})
    assert not r.is_error
    assert r.structured_content == {
        "stdout": "5050\n", "stderr": "", "exit_code": 0, "timed_out": False, "truncated": False,
    }
    assert seen == {"code": "print(sum(range(101)))", "timeout_s": 5, "memory_mb": 256}


def test_failing_program_is_a_result_not_a_tool_error(monkeypatch):
    monkeypatch.setattr(
        mcp_server, "run_code",
        lambda *a, **k: Result(stdout="", stderr="ZeroDivisionError\n", exit_code=1, timed_out=False, truncated=False),
    )
    r = call("run_python", {"code": "1/0"})
    assert not r.is_error
    assert r.structured_content["exit_code"] == 1


@pytest.mark.parametrize("args", [{"code": "x", "timeout_s": 999}, {"code": "x", "memory_mb": 8}, {}])
def test_out_of_bounds_arguments_rejected_before_running(monkeypatch, args):
    monkeypatch.setattr(mcp_server, "run_code", lambda *a, **k: pytest.fail("run_code must not be reached"))
    assert call("run_python", args).is_error


def test_docker_down_is_reported_to_the_agent(monkeypatch):
    def boom(*a, **k):
        raise docker.errors.DockerException("daemon not reachable")

    monkeypatch.setattr(mcp_server, "run_code", boom)
    r = call("run_python", {"code": "print(1)"})
    assert r.is_error
    assert "Docker daemon" in r.content[0].text


def _docker_available() -> bool:
    try:
        docker.from_env().images.get(mcp_server.IMAGE)
        return True
    except docker.errors.DockerException:
        return False


@pytest.mark.skipif(not _docker_available(), reason="needs Docker and the sandbox image")
def test_end_to_end_through_real_sandbox():
    r = call("run_python", {"code": "import os; print(os.getuid())"})
    assert not r.is_error
    assert r.structured_content["stdout"].strip() == "1000"


def test_capacity_exhaustion_tells_agent_to_retry(monkeypatch):
    def busy(*a, **k):
        raise runner.SandboxBusy("all 4 sandbox slots busy for 10s; retry later")

    monkeypatch.setattr(mcp_server, "run_code", busy)
    r = call("run_python", {"code": "print(1)"})
    assert r.is_error
    assert "call again" in r.content[0].text
