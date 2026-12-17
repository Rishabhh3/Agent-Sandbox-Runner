"""
Sandboxed execution of untrusted code in a disposable Docker container.

Every call creates a fresh container, runs one program in it, and destroys it.
Nothing persists between calls.
"""

import functools
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import docker
import docker.types
import requests.exceptions

IMAGE = "sandbox-python:latest"
MAX_OUTPUT_BYTES = 64 * 1024  # truncate anything beyond this
TMPFS_MB = 32                 # the only sizeable writable area, /tmp

# Per-process rlimits, a backstop behind the cgroup and tmpfs caps. RLIMIT_NPROC
# is deliberately absent: it counts every process of the uid, and without
# user-namespace remapping uid 1000 is shared by all sandboxes (and the host
# user with that uid), so it would throttle neighbours. pids_limit does that job.
ULIMITS = [
    docker.types.Ulimit(name="fsize", soft=TMPFS_MB * 1024 * 1024, hard=TMPFS_MB * 1024 * 1024),
    docker.types.Ulimit(name="nofile", soft=1024, hard=1024),
]
SECCOMP_PROFILE = Path(__file__).parent.joinpath("seccomp/sandbox.json").read_text()

# Request limits, shared by every front end (HTTP API, MCP server) so they
# cannot drift apart. Inclusive bounds.
TIMEOUT_S_RANGE = (1, 30)
MEMORY_MB_RANGE = (64, 1024)

# Host-wide cap on simultaneous sandboxes. Per-container limits do nothing
# against a caller that starts many containers at once: 40 parallel calls at
# 1 GB each would ask the host for 40 GB. Worst case is now this many times
# MEMORY_MB_RANGE[1]. A call that finds every slot taken waits QUEUE_WAIT_S,
# then fails with SandboxBusy instead of queueing without bound.
MAX_CONCURRENT_RUNS = int(os.environ.get("SANDBOX_MAX_CONCURRENT", "4"))
QUEUE_WAIT_S = 10.0
_slots = threading.BoundedSemaphore(MAX_CONCURRENT_RUNS)


class SandboxBusy(Exception):
    """Every sandbox slot stayed taken for QUEUE_WAIT_S; the caller should retry later."""


@functools.cache
def _client() -> docker.DockerClient:
    # Created on first use rather than at import, so a front end can start (and
    # report a clear error per call) while the Docker daemon is down.
    return docker.from_env()


@dataclass
class Result:
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    truncated: bool


class _StageClock:
    """Records seconds spent in each stage of a run into a caller-supplied dict."""

    def __init__(self, stages: dict[str, float] | None):
        self.stages = stages
        self.t = time.perf_counter()

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        if self.stages is not None:
            self.stages[name] = now - self.t
        self.t = now


def run_code(
    code: str,
    timeout_s: int = 5,
    memory_mb: int = 256,
    stages: dict[str, float] | None = None,
) -> Result:
    """Run `code` in a fresh sandbox.

    If `stages` is given, it is filled with seconds per stage (queue, setup,
    create, start, wait, logs, remove); used by bench/.
    """
    clock = _StageClock(stages)
    if not _slots.acquire(timeout=QUEUE_WAIT_S):
        raise SandboxBusy(
            f"all {MAX_CONCURRENT_RUNS} sandbox slots busy for {QUEUE_WAIT_S:g}s; retry later"
        )
    clock.lap("queue")
    try:
        return _run_in_container(code, timeout_s, memory_mb, clock)
    finally:
        _slots.release()


def _run_in_container(code: str, timeout_s: int, memory_mb: int, clock: _StageClock) -> Result:
    # The code goes in a host temp dir which we bind-mount read-only.
    # Passing it as a command-line argument would break on long input.
    workdir = tempfile.mkdtemp(prefix="sandbox-")
    Path(workdir, "main.py").write_text(code)
    # mkdtemp makes the dir 0700 for the host user, and on a Linux host the
    # bind mount keeps real ownership, so container uid 1000 could not read it
    # (Docker Desktop's file sharing hides this). 0711 lets uid 1000 reach the
    # file by its exact path without letting other host users list the dir.
    os.chmod(workdir, 0o711)
    os.chmod(Path(workdir, "main.py"), 0o644)
    clock.lap("setup")

    container = None
    try:
        container = _client().containers.create(
            image=IMAGE,
            command=["python", "/sandbox/main.py"],

            # --- isolation ---
            network_disabled=True,          # no network at all
            mem_limit=f"{memory_mb}m",
            memswap_limit=f"{memory_mb}m",  # must equal mem_limit or swap defeats the cap
            pids_limit=64,                  # stops fork bombs
            ulimits=ULIMITS,                # file size and open-file backstops
            cpu_quota=50000,                # 0.5 CPU (period defaults to 100000)
            read_only=True,                 # read-only root filesystem
            cap_drop=["ALL"],               # drop every Linux capability
            security_opt=["no-new-privileges", f"seccomp={SECCOMP_PROFILE}"],
            user="1000:1000",               # non-root
            init=True,                      # tini as PID 1, reaps zombies

            # one small writable scratch area, in RAM, non-executable
            tmpfs={"/tmp": f"rw,size={TMPFS_MB}m,noexec,nosuid"},
            # Docker mounts a writable 64 MB /dev/shm by default. multiprocessing
            # needs it for semaphores, so shrink it rather than remove it.
            shm_size="1m",

            # code is mounted read-only so the program can't rewrite itself
            volumes={workdir: {"bind": "/sandbox", "mode": "ro"}},

            # cap log size at the daemon so an output flood can't OOM the host
            log_config={"type": "json-file", "config": {"max-size": "1m"}},
        )
        clock.lap("create")

        container.start()
        clock.lap("start")

        timed_out = False
        try:
            exit_code = container.wait(timeout=timeout_s)["StatusCode"]
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
            # docker-py signals a wait timeout as a connection error. Ugly, but real.
            timed_out = True
            exit_code = -1
            container.kill()
        clock.lap("wait")

        stdout = container.logs(stdout=True, stderr=False)
        stderr = container.logs(stdout=False, stderr=True)
        truncated = len(stdout) > MAX_OUTPUT_BYTES or len(stderr) > MAX_OUTPUT_BYTES
        clock.lap("logs")

        return Result(
            stdout=stdout[:MAX_OUTPUT_BYTES].decode("utf-8", "replace"),
            stderr=stderr[:MAX_OUTPUT_BYTES].decode("utf-8", "replace"),
            exit_code=exit_code,
            timed_out=timed_out,
            truncated=truncated,
        )

    finally:
        if container is not None:
            container.remove(force=True)
        shutil.rmtree(workdir, ignore_errors=True)
        clock.lap("remove")
