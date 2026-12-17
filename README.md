# Agent Sandbox Runner

[![tests](https://github.com/Rishabhh3/Agent-Sandbox-Runner/actions/workflows/tests.yml/badge.svg)](https://github.com/Rishabhh3/Agent-Sandbox-Runner/actions/workflows/tests.yml)

A service that executes untrusted, LLM-generated code inside disposable Docker
containers and returns the output, without letting that code affect the host.
Agents reach it as an MCP tool (`run_python`) or over a plain HTTP API.

Every request gets a fresh container: no network, capped memory and CPU, a
read-only root filesystem (writable only in a 32 MB `/tmp` and a 1 MB
`/dev/shm`, both non-executable), a process-count limit, dropped Linux capabilities,
a non-root user, and a hand-written seccomp allowlist of 114 syscalls (Docker's
default allows 380). The container is destroyed when the run finishes.

A fresh sandbox runs `print(1)` in **136 ms at p50 (208 ms p95)**, and the
seccomp allowlist adds no measurable start-up cost, where Docker's default
profile adds 17 ms ([benchmarks](#performance)).

In a [recorded session](demo/audit.md), an agent given only this sandbox was
asked to break out of it. Every escape attempt failed, and it found one real
gap, a writable 64 MB `/dev/shm`, which is now capped ([details](#demo)).

## Containment

| Attack                                 | Contained by                                     | Result                                  |
| -------------------------------------- | ------------------------------------------------ | --------------------------------------- |
| Fork bomb                              | `pids_limit=64`                                  | process creation fails, host unaffected |
| Memory balloon (2GB under a 1GB cap)   | `mem_limit` + `memswap_limit`                    | OOM-killed                              |
| Infinite loop                          | host-side wall-clock kill                        | `timed_out=true`                        |
| Network exfiltration                   | `network_disabled=True`                          | connection fails                        |
| Disk filler (1GB)                      | `fsize` ulimit + `tmpfs size=32m`                | `EFBIG` at 32 MB; `ENOSPC` across files |
| Second scratch area (`/dev/shm`)       | `shm_size=1m` (Docker's default is 64 MB)        | `ENOSPC` past 1 MB; multiprocessing works |
| File-descriptor exhaustion             | `nofile` ulimit = 1024                           | `EMFILE`                                |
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

## Demo

Two unedited Claude Code sessions, recorded with every built-in tool disabled
so the sandbox's `run_python` MCP tool was the agent's only way to execute
anything:

- [**Auditing its own sandbox**](demo/audit.md): asked to escape like a
  penetration tester. In 6 tool calls it confirmed no network (not even
  loopback), no root, a read-only filesystem, non-executable scratch space, and
  disk, memory, and fork limits that hold. It also found that Docker's default
  64 MB `/dev/shm` was a writable area the README didn't mention. That is now
  capped at 1 MB (multiprocessing still needs it), with a regression test.
  Its other suggestion, rlimits behind the cgroup caps, was taken for file
  size and open files but not process count: `RLIMIT_NPROC` counts every
  process of uid 1000, which without user-namespace remapping is shared by all
  sandboxes.
- [**Solving a problem by running code**](demo/solve.md): finds the first
  10-digit prime in the digits of e by computing e to 1,000 digits with integer
  arithmetic; one sandbox call, 0.24 s round trip.

Re-record with `python demo/run_demo.py` (needs the `claude` CLI, logged in).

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

## Performance

Measured on an Apple M4 under Docker Desktop 29.1 (linuxkit 6.12 VM, aarch64).
Full tables and raw samples are in [`bench/results/`](bench/results/).

**Cold start**: 100 runs of `print(1)` per seccomp profile, interleaved in
shuffled order so host drift hits every profile equally.

| seccomp profile          | p50     | p95     |
| ------------------------ | ------: | ------: |
| this project (114 rules) | 136 ms  | 208 ms  |
| Docker default (~380)    | 153 ms  | 206 ms  |
| none (`unconfined`)      | 135 ms  | 182 ms  |

Where the 136 ms goes:

| stage    | p50   | share |                                                  |
| -------- | ----: | ----: | ------------------------------------------------ |
| `start`  | 51 ms | 38%   | namespaces, cgroups, seccomp install, tini        |
| `create` | 39 ms | 29%   | Docker API call with the full container config    |
| `wait`   | 19 ms | 14%   | the Python interpreter itself starts, runs, exits |
| `remove` | 13 ms | 9%    |                                                   |
| `logs`   | 12 ms | 9%    | two API calls, stdout and stderr                  |

Python itself is 14% of the request; the other 86% is container lifecycle,
so a pool of pre-started containers is the next lever, not interpreter tuning.

**seccomp cost.** Two separate effects:

- *Per container:* Docker's default profile adds 17 ms at p50 (bootstrap 95%
  CI 11 to 22 ms), almost all in `start` (+12.5 ms), the stage where the
  filter is compiled and installed. This project's 3 KB profile is
  indistinguishable from no filter (CI −5 to +4 ms); Docker's is 13 KB.
- *Per syscall:* measured inside the sandbox over 1M calls, any filter costs
  about 22 ns per call, the same for both profiles: +18% on `getppid` (the
  cheapest syscall there is), +4% on `stat`. A shorter allowlist does not make
  each syscall cheaper; it makes the container start faster.

Reproduce:

```bash
python bench/cold_start.py         # ~1 min
python bench/syscall_overhead.py   # ~5 min
```

## Configuration

| Variable                 | Default | Meaning                                                                 |
| ------------------------ | ------- | ----------------------------------------------------------------------- |
| `SANDBOX_MAX_CONCURRENT` | `4`     | Sandboxes that may run at once. Worst-case memory is this × 1 GB.        |

When every slot is taken, a call waits up to 10s, then fails: HTTP returns
`503` with `Retry-After`, and MCP returns a tool error telling the agent to retry.

## Known limitations

- No user-namespace remapping, so container uid 1000 is host uid 1000.
- The seccomp profile targets x86_64 and aarch64 only; CI runs the full suite
  on both (GitHub Actions, Ubuntu 24.04).
- The concurrency cap is per process: running several server processes
  multiplies it.
- Every request pays the full container lifecycle (136 ms p50); there is no
  warm container pool.
- Benchmarks are from one machine (Apple M4, Docker Desktop). A native Linux
  host avoids the VM hop and will differ.
- Python only.

## Seccomp profile

`seccomp/sandbox.json` allows 114 syscalls and returns `EPERM` for everything
else. Docker's default profile (`seccomp/default.json`, kept for comparison)
allows 380.

On x86_64 it also allows `arch_prctl` (every x86_64 process needs it to set up
thread-local storage) and 27 legacy syscalls such as `unlink`, `mkdir`, and
`fork`. glibc on x86_64 still calls these directly where aarch64, which never
had them, uses `unlinkat`, `mkdirat`, and `clone`. Each one is only allowed if
its modern equivalent already is, so they add no kernel attack surface:
`unlink(p)` is `unlinkat(AT_FDCWD, p, 0)`, and `fork()` is `clone` without
namespace flags. Legacy forms of still-blocked calls (`signalfd`, `mknod`,
`inotify_init`, `alarm`) stay blocked.

The first CI run caught both gaps, along with a bind-mount permission bug,
which Docker Desktop on macOS had hidden. That's the case for running the
suite on native Linux for both architectures.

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
