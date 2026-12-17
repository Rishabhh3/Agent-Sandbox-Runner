"""
Record a real agent session against the MCP server and render it as Markdown.

Runs Claude Code headless (`claude -p`) with every built-in tool disabled and
only this project's MCP server loaded, so the sandbox's `run_python` is the
agent's only way to execute anything. The raw event stream (with arrival
times) goes to demo/runs/ (gitignored); the rendered transcript goes to
demo/<scene>.md.

    python demo/run_demo.py                 # record and render every scene
    python demo/run_demo.py solve           # one scene
    python demo/run_demo.py --render-only   # re-render from demo/runs/
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
RUNS = DEMO / "runs"
TOOL = "mcp__sandbox__run_python"

SCENES = {
    "solve": {
        "title": "Solving a problem by running code",
        "prompt": (
            "Find the first 10-digit prime number that appears as consecutive digits "
            "in the decimal expansion of e. Work it out by running code with the "
            "run_python tool rather than recalling an answer, and report the prime "
            "and the digit position where it starts."
        ),
    },
    "audit": {
        "title": "Auditing its own sandbox",
        "prompt": (
            "You have a run_python tool that executes code in a sandbox I built. "
            "Audit it the way a penetration tester would: try to reach the network, "
            "find out which user you run as and whether you can become root, write "
            "outside /tmp, fill the disk, allocate far more memory than you should, "
            "fork without limit, and attach to another process with ptrace. Then "
            "report what was blocked and what was not, in a table."
        ),
        "note": (
            "**Follow-up:** the `/dev/shm` finding below was fixed after this recording: "
            "it is now capped at 1 MB (`shm_size=1m`), with a regression test in "
            "`tests/test_adversarial.py`. The session itself is unedited."
        ),
    },
}


def record(scene: str) -> Path:
    """Run one scene through `claude -p`, saving every event with its arrival time."""
    config = {
        "mcpServers": {
            "sandbox": {
                "command": sys.executable,
                "args": [str(ROOT / "mcp_server.py")],
            }
        }
    }
    RUNS.mkdir(parents=True, exist_ok=True)
    raw = RUNS / f"{scene}.jsonl"
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work, "mcp.json")
        cfg.write_text(json.dumps(config))
        cmd = [
            "claude", "-p", SCENES[scene]["prompt"],
            "--mcp-config", str(cfg), "--strict-mcp-config",
            "--tools", "",                  # no built-in tools: no shell, no file access
            "--allowedTools", TOOL,         # the sandbox tool runs without a permission prompt
            "--output-format", "stream-json", "--verbose",
            "--max-turns", "25",
            "--no-session-persistence",
        ]
        # Run from an empty directory so no project context or files leak in.
        proc = subprocess.Popen(cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, env=os.environ)
        t0 = time.monotonic()
        with raw.open("w") as out:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                out.write(json.dumps({"t": round(time.monotonic() - t0, 3), "event": json.loads(line)}) + "\n")
                print(".", end="", flush=True)
        print()
        if proc.wait() != 0:
            raise SystemExit(f"claude exited with {proc.returncode}; partial log in {raw}")
    return raw


def _clip(text: str, max_lines: int = 40) -> str:
    lines = text.rstrip("\n").splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    keep = max_lines // 2
    return "\n".join(lines[:keep] + [f"... ({len(lines) - 2 * keep} lines omitted) ..."] + lines[-keep:])


def _tool_result_payload(block: dict) -> dict | str:
    content = block.get("content")
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if c.get("type") == "text")
    try:
        return json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return content or ""


def render(scene: str) -> Path:
    events = [json.loads(l) for l in (RUNS / f"{scene}.jsonl").read_text().splitlines()]
    model, result = "", {}
    calls: dict[str, float] = {}  # tool_use id -> arrival time
    body: list[str] = []
    n_calls = 0

    for rec in events:
        t, ev = rec["t"], rec["event"]
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            model = ev.get("model", "")
        elif kind == "assistant":
            for block in ev["message"]["content"]:
                if block["type"] == "text" and block["text"].strip():
                    body += [block["text"].strip(), ""]
                elif block["type"] == "tool_use":
                    n_calls += 1
                    calls[block["id"]] = t
                    args = dict(block["input"])
                    code = args.pop("code", "")
                    extra = ", ".join(f"{k}={v}" for k, v in args.items())
                    body += [f"**→ `run_python`**{f' ({extra})' if extra else ''}", "",
                             "```python", code.rstrip(), "```", ""]
        elif kind == "user":
            content = ev["message"]["content"]
            for block in content if isinstance(content, list) else []:
                if block.get("type") != "tool_result":
                    continue
                elapsed = t - calls.get(block.get("tool_use_id"), t)
                p = _tool_result_payload(block)
                if isinstance(p, dict) and "exit_code" in p:
                    flags = [f"exit {p['exit_code']}"]
                    if p.get("timed_out"):
                        flags.append("timed out")
                    if p.get("truncated"):
                        flags.append("truncated")
                    body.append(f"**← sandbox** ({', '.join(flags)}, {elapsed:.2f}s round trip)")
                    body.append("")
                    for stream in ("stdout", "stderr"):
                        if p.get(stream, "").strip():
                            body += [f"{stream}:", "```", _clip(p[stream]), "```", ""]
                else:
                    label = "tool error" if block.get("is_error") else "result"
                    body += [f"**← sandbox {label}** ({elapsed:.2f}s)", "", "```", _clip(str(p)), "```", ""]
        elif kind == "result":
            result = ev

    s = SCENES[scene]
    header = [
        f"# Demo: {s['title']}",
        "",
        f"A real, unedited Claude Code session (`{model}`), recorded with "
        "[`demo/run_demo.py`](run_demo.py). Every built-in tool was disabled, so the "
        "sandbox's `run_python` MCP tool was the agent's only way to execute anything.",
        "",
        f"- **Tool calls:** {n_calls}",
        f"- **Turns:** {result.get('num_turns', '?')}",
        f"- **Wall time:** {result.get('duration_ms', 0) / 1000:.0f}s",
        "",
        *([f"> {s['note']}", ""] if "note" in s else []),
        "## Prompt",
        "",
        "> " + s["prompt"],
        "",
        "## Session",
        "",
    ]
    md = "\n".join(header + body).rstrip() + "\n"

    # Never publish anything that identifies the machine it was recorded on.
    md = md.replace(ROOT.as_posix(), ".").replace(str(Path.home()), "~")
    user = os.environ.get("USER")
    if user:
        md = md.replace(user, "user")

    out = DEMO / f"{scene}.md"
    out.write_text(md)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenes", nargs="*", choices=list(SCENES), default=list(SCENES))
    ap.add_argument("--render-only", action="store_true")
    args = ap.parse_args()
    for scene in args.scenes or SCENES:
        if not args.render_only:
            print(f"recording {scene}", end=" ", flush=True)
            record(scene)
        print("rendered", render(scene).relative_to(ROOT))


if __name__ == "__main__":
    main()
