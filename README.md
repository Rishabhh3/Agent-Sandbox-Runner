# Agent Sandbox Runner

[![tests](https://github.com/Rishabhh3/Agent-Sandbox-Runner/actions/workflows/tests.yml/badge.svg)](https://github.com/Rishabhh3/Agent-Sandbox-Runner/actions/workflows/tests.yml)

A service that executes untrusted, LLM-generated code inside disposable Docker
containers and returns the output, without letting that code affect the host.
Agents reach it as an MCP tool (`run_python`) or over a plain HTTP API.

Every request runs in a container that has never run anything else: no
network, capped memory and CPU, a read-only root filesystem (writable only in a
32 MB `/tmp`, a 1 MB `/dev/shm`, and the 5 MB `/sandbox` holding the program,
all non-executable), a process-count limit, dropped Linux capabilities, a
non-root user, and a hand-written seccomp allowlist of 114 syscalls (Docker's
default allows 380). The container is destroyed when the run finishes. A small
pool of containers is started ahead of time, so most requests skip container
start-up entirely; a pooled container is still used for exactly one program.

A request runs `print(1)` in **30 ms at p50 (47 ms p95)** from the warm pool,
against 117 ms when the container is created on demand. The seccomp allowlist
costs 4.5 ms at container start, where Docker's default profile costs 20 ms
([benchmarks](#performance)).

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
| Output flood                           | host reads ≤64 KB per stream; daemon keeps no logs | truncated, nothing written to host disk |
| State left for the next run            | every container, pooled or not, runs one program | next run sees a clean container         |
| `ptrace`, `process_vm_readv/writev`    | seccomp allowlist                                | `EPERM` (Docker's default allows these) |
| Fileless exec via `memfd_create`       | seccomp allowlist                                | `EPERM` (would bypass `noexec /tmp`)    |
| Namespace creation (`unshare`, `clone`) | seccomp: `clone` allowed only without `CLONE_NEW*` | `EPERM`; threads still work          |
| Kernel attack surface (`bpf`, `mount`, `keyctl`, `perf_event_open`, `io_uring_setup`) | seccomp allowlist | `EPERM`                        |
| Parallel-call flood                    | host-wide cap of 4 concurrent sandboxes          | excess calls get a busy error after 10s |

Each row is an executable test in `tests/test_adversarial.py` (single-use is in
`tests/test_pool.py`), and the whole suite runs twice: once through a pooled
container and once through a freshly created one. The seccomp tests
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

Measured on an Apple M4 under Docker Desktop 29.1 (linuxkit 6.12 VM, aarch64),
with no other containers running. Full tables and raw samples are in
[`bench/results/`](bench/results/).

**Warm vs cold.** `print(1)`, 100 runs each, interleaved in shuffled order.

| path                                  | p50    | p95    |
| ------------------------------------- | -----: | -----: |
| warm (pre-started pooled container)   | 30 ms  | 47 ms  |
| cold (container created on demand)    | 117 ms | 133 ms |

The cold figure is from the cold-only benchmark. Cold runs interleaved with
warm ones measured 143 ms, because they compete with the pool's refills for the
Docker daemon; 117 ms is the fairer baseline, giving a 3.9x speed-up at p50.

Where the time goes:

| stage     | warm  | cold  |                                                        |
| --------- | ----: | ----: | ------------------------------------------------------ |
| `create`  | –     | 47 ms | Docker API call with the full container config          |
| `start`   | –     | 48 ms | namespaces, cgroups, seccomp install, tini, interpreter |
| `deliver` | 4 ms  | 3 ms  | attach and write the program to the loader's stdin      |
| `run`     | 22 ms | 16 ms | run it, stream output back, process exits               |
| `exit`    | 3 ms  | 3 ms  | collect the exit code                                   |

Container removal (about 13 ms) happens after the response and is in neither
column. 81% of a cold request is create and start, which is exactly what the
pool takes off the request path.

**Back-to-back burst.** 100 requests with no pause between them, faster than
the pool can be refilled one container at a time:

|           | p50    | p95    | requests/s | served from pool |
| --------- | -----: | -----: | ---------: | ---------------: |
| with pool | 72 ms  | 149 ms | 11.6       | 100/100          |
| no pool   | 128 ms | 148 ms | 7.7        | –                |

The first version of the pool lost this comparison (6.2 requests/s, 404 ms
p95): when it ran dry, each request started its own cold container in
parallel with the refill, and the two slowed each other down. Now the pool
refills with one worker per slot, and a request that finds it empty waits for
the refill already in progress instead.

**seccomp cost.** Two separate effects:

- *Per container:* compared with no filter, this project's 3 KB profile adds
  4.5 ms at p50 to a cold start (bootstrap 95% CI 2 to 8 ms). Docker's 13 KB
  default adds 15.5 ms more than that (CI 13 to 18 ms), almost all in `start`,
  where the filter is compiled and installed. Warm requests pay neither: the
  filter was installed before the request arrived.
- *Per syscall:* measured inside the sandbox over 1M calls, any filter costs
  about 22 ns per call, the same for both profiles: +17% on `getppid` (the
  cheapest syscall there is), +5% on `stat`. A shorter allowlist does not make
  each syscall cheaper; it makes the container start faster.

Reproduce:

```bash
python bench/warm_pool.py          # ~1 min
python bench/cold_start.py         # ~1 min
python bench/syscall_overhead.py   # ~5 min
```

## Configuration

| Variable                 | Default | Meaning                                                                 |
| ------------------------ | ------- | ----------------------------------------------------------------------- |
| `SANDBOX_MAX_CONCURRENT` | `4`     | Sandboxes that may run at once. Worst-case memory is this × 1 GB.        |
| `SANDBOX_POOL_SIZE`      | `2`     | Pre-started containers kept ready. `0` disables the pool.               |

When every slot is taken, a call waits up to 10s, then fails: HTTP returns
`503` with `Retry-After`, and MCP returns a tool error telling the agent to retry.

## How a run works

Each container starts a small loader (`runner.LOADER`) that blocks reading its
stdin. Pooled containers are created and started ahead of time and wait there;
a cold request does the same steps on demand.

1. The host attaches to the container's stdin, stdout and stderr in one
   connection, writes the program, and closes stdin.
2. The loader writes the program to `/sandbox/main.py`, sends one NUL byte on
   stdout as proof it is alive, then runs it as `__main__` in the interpreter
   that is already running. Tracebacks, `__file__`, `inspect`, and
   multiprocessing (`fork` and `spawn`) behave as for a plain `python main.py`.
3. The host reads output as it streams back, keeping at most 64 KB per stream,
   and kills the container at the time limit.
4. The used container is removed in the background, after the response.

The NUL byte is how the host tells a dead pooled container (nothing ran, so
retry cold) from a program that ran and failed; nothing of the program runs
before it, so the program cannot forge it. Pooled containers get only the
default 256 MB limit; requests for other limits run cold. Every container is
labeled with its creator's host and PID, so ones orphaned by a crash are
removed the next time a pool starts.

## Known limitations

- No user-namespace remapping, so container uid 1000 is host uid 1000.
- The seccomp profile targets x86_64 and aarch64 only; CI runs the full suite
  on both (GitHub Actions, Ubuntu 24.04).
- The concurrency cap is per process: running several server processes
  multiplies it.
- The pool is per process. A tight loop of requests outruns its refill and
  waits for containers to be ready (72 ms p50 back-to-back, against 30 ms when
  requests are spaced out); it is still faster than having no pool.
- `multiprocessing`'s `forkserver` start method fails: it needs Unix sockets,
  which the seccomp profile blocks. The image's Python 3.11 defaults to `fork`;
  Python 3.14 made `forkserver` the Linux default, so upgrading the image needs
  this revisited.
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
