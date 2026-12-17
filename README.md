# Agent Sandbox Runner

A service that executes untrusted, LLM-generated code inside disposable Docker
containers and returns the output, without letting that code affect the host.
Agents reach it as an MCP tool (`run_python`) or over a plain HTTP API.

Every request gets a fresh container: no network, capped memory and CPU, a
read-only root filesystem, a process-count limit, dropped Linux capabilities,
a non-root user, and a hand-written seccomp allowlist of 114 syscalls (Docker's
default allows 380). The container is destroyed when the run finishes.

## Containment

| Attack                                 | Contained by                                     | Result                                  |
| -------------------------------------- | ------------------------------------------------ | --------------------------------------- |
| Fork bomb                              | `pids_limit=64`                                  | process creation fails, host unaffected |
| Memory balloon (2GB under a 1GB cap)   | `mem_limit` + `memswap_limit`                    | OOM-killed                              |
| Infinite loop                          | host-side wall-clock kill                        | `timed_out=true`                        |
| Network exfiltration                   | `network_disabled=True`                          | connection fails                        |
| Disk filler (1GB)                      | `tmpfs size=32m`                                 | `ENOSPC`                                |
| Writing to `/etc`                      | `read_only=True`                                 | read-only filesystem error              |
| Privilege escalation                   | `user=1000`, `cap_drop=ALL`, `no-new-privileges` | runs as uid 1000                        |
| Output flood                           | daemon log cap + response truncation             | truncated, host unaffected              |
| `ptrace`, `process_vm_readv/writev`    | seccomp allowlist                                | `EPERM` (Docker's default allows these) |
| Fileless exec via `memfd_create`       | seccomp allowlist                                | `EPERM` (would bypass `noexec /tmp`)    |
| Namespace creation (`unshare`, `clone`) | seccomp: `clone` allowed only without `CLONE_NEW*` | `EPERM`; threads still work          |
| Kernel attack surface (`bpf`, `mount`, `keyctl`, `perf_event_open`, `io_uring_setup`) | seccomp allowlist | `EPERM`                        |
| Parallel-call flood                    | host-wide cap of 4 concurrent sandboxes          | excess calls get a busy error after 10s |

Each row is an executable test in `tests/test_adversarial.py`. The seccomp tests
for syscalls Docker's default profile allows fail if the runner is pointed back
at `seccomp/default.json`, so they check this profile specifically, not just
"some seccomp profile is on".

## Setup

Build the sandbox image (do this once — building it inside a request would
turn a 300ms call into a 40-second one):

```bash
docker build -f Dockerfile.sandbox -t sandbox-python:latest .
```

Install and run:

```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

## Usage

```bash
curl -X POST localhost:8000/run \
  -H 'Content-Type: application/json' \
  -d '{"code": "print(sum(range(101)))", "timeout_s": 5}'
```

```json
{
  "stdout": "5050\n",
  "stderr": "",
  "exit_code": 0,
  "timed_out": false,
  "truncated": false
}
```

## Use it from an agent (MCP)

`mcp_server.py` exposes the runner as an [MCP](https://modelcontextprotocol.io)
tool, `run_python`, so any MCP client can discover it with a typed schema and
call it with no per-agent HTTP glue. It calls `runner.run_code` directly; the
FastAPI service is a separate front end over the same function, and both enforce
the same limits.

Register it with Claude Code (stdio, launched on demand):

```bash
claude mcp add sandbox -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"
```

Or in any client's JSON config:

```json
{
  "mcpServers": {
    "sandbox": {
      "command": "/abs/path/to/.venv/bin/python",
      "args": ["/abs/path/to/mcp_server.py"]
    }
  }
}
```

For a networked client, serve Streamable HTTP instead (binds 127.0.0.1 by default):

```bash
python mcp_server.py --http --port 8001   # endpoint: http://127.0.0.1:8001/mcp
```

The tool returns the same fields as `POST /run`, as structured content. A
program that crashes or exits non-zero is a normal result; only sandbox
failures (Docker down, image not built, bad arguments) come back as tool errors.

## Tests

```bash
pytest tests/ -v
```

## Configuration

| Variable                 | Default | Meaning                                                                 |
| ------------------------ | ------- | ----------------------------------------------------------------------- |
| `SANDBOX_MAX_CONCURRENT` | `4`     | Sandboxes that may run at once. Worst-case memory is this × 1 GB.        |

When every slot is taken, a call waits up to 10s, then fails: HTTP returns
`503` with `Retry-After`, and MCP returns a tool error telling the agent to retry.

## Known limitations

- No user-namespace remapping, so container uid 1000 is host uid 1000.
- The seccomp profile was traced and tested on aarch64. It lists x86_64, but
  omits legacy x86_64-only syscalls (`open`, `stat`, `mkdir`, ...) that modern
  glibc does not use; a binary that calls them directly gets `EPERM`.
- The concurrency cap is per process: running several server processes
  multiplies it.
- Cold start is ~200-400ms per request; there is no warm container pool.
- Python only.

## Seccomp profile

`seccomp/sandbox.json` allows 114 syscalls and returns `EPERM` for everything
else. Docker's default profile (`seccomp/default.json`, kept for comparison)
allows 380.

### Deriving the profile

The allowlist was built by tracing `strace -f -c` over a workload exercising
interpreter startup, imports, file I/O, subprocess, and threading, then adding a
reviewed safety margin for paths a single trace cannot reach — process exit and
signal return (invisible to `strace -c` because they never return), vectored I/O,
and filesystem calls a user script may plausibly make.

`clone` is argument-filtered rather than denied: allowed only when the flags
argument sets no `CLONE_NEW*` bit, so threading works but namespace creation
fails. `clone3` returns ENOSYS rather than EPERM, because seccomp cannot inspect
its struct argument — ENOSYS makes glibc fall back to the filtered `clone`.
