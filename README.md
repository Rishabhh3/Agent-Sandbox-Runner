# Agent Sandbox Runner

An HTTP service that executes untrusted, LLM-generated code inside disposable
Docker containers and returns the output, without letting that code affect the host.

Every request gets a fresh container: no network, capped memory and CPU, a
read-only root filesystem, a process-count limit, dropped Linux capabilities,
and a non-root user. The container is destroyed when the run finishes.

## Containment

| Attack                                 | Contained by                                     | Result                                  |
| -------------------------------------- | ------------------------------------------------ | --------------------------------------- |
| Fork bomb                              | `pids_limit=64`                                  | process creation fails, host unaffected |
| Memory balloon (2GB under a 128MB cap) | `mem_limit` + `memswap_limit`                    | OOM-killed                              |
| Infinite loop                          | host-side wall-clock kill                        | `timed_out=true`                        |
| Network exfiltration                   | `network_disabled=True`                          | connection fails                        |
| Disk filler (1GB)                      | `tmpfs size=32m`                                 | `ENOSPC`                                |
| Writing to `/etc`                      | `read_only=True`                                 | read-only filesystem error              |
| Privilege escalation                   | `user=1000`, `cap_drop=ALL`, `no-new-privileges` | runs as uid 1000                        |
| Output flood                           | daemon log cap + response truncation             | truncated, host unaffected              |

Each row is an executable test in `tests/test_adversarial.py`.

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

## Tests

```bash
pytest tests/ -v
```

## Known limitations

- Uses Docker's default seccomp profile rather than a hand-written syscall
  allowlist, so a kernel exploit through an unnecessary syscall is not blocked.
- No user-namespace remapping, so container uid 1000 is host uid 1000.
- Cold start is ~200-400ms per request; there is no warm container pool.
- Python only.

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
