"""
Sandboxed execution of untrusted code in a disposable Docker container.

Every call runs one program in a container that has never run anything else,
and that container is destroyed afterwards. Nothing persists between calls.

To cut latency, a small pool of containers is created and started ahead of
time. Each sits in a loader that waits on stdin. A request writes its code to
stdin, the loader runs it in the already-started interpreter, and the container
exits. A pooled container still runs exactly one program; "warm" only means
create and start happened before the request arrived. Requests the pool cannot
serve (non-default memory, pool empty) do the same thing cold.
"""

import atexit
import collections
import functools
import os
import queue
import socket
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import docker
import docker.errors
import docker.types

IMAGE = "sandbox-python:latest"
MAX_OUTPUT_BYTES = 64 * 1024  # per stream; the host reads and discards anything beyond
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
DEFAULT_MEMORY_MB = 256
MAX_CODE_CHARS = 1_000_000

# Host-wide cap on simultaneous sandboxes. Per-container limits do nothing
# against a caller that starts many containers at once: 40 parallel calls at
# 1 GB each would ask the host for 40 GB. Worst case is now this many times
# MEMORY_MB_RANGE[1]. A call that finds every slot taken waits QUEUE_WAIT_S,
# then fails with SandboxBusy instead of queueing without bound.
MAX_CONCURRENT_RUNS = int(os.environ.get("SANDBOX_MAX_CONCURRENT", "4"))
QUEUE_WAIT_S = 10.0
_slots = threading.BoundedSemaphore(MAX_CONCURRENT_RUNS)

# Pre-started containers kept ready, at DEFAULT_MEMORY_MB. 0 disables the pool.
POOL_SIZE = int(os.environ.get("SANDBOX_POOL_SIZE", "2"))
# How long a request waits for an in-flight refill before going cold. A
# create + start takes ~100 ms, so this only matters if the daemon is stalling.
POOL_WAIT_S = 0.5

# Every container this module creates carries this label, valued "<host>:<pid>"
# of the creating process, so containers orphaned by a crash can be found and
# removed by the next process to start a pool.
OWNER_LABEL = "agent-sandbox-runner.owner"

# A live loader acknowledges the code within milliseconds. If nothing arrives
# within ACK_WAIT_S the host asks Docker whether the container is still running:
# attaching to an exited container yields a stream that never closes, so
# silence alone cannot tell "dead" from "slow".
ACK_WAIT_S = 1.0

CODE_PATH = "/sandbox/main.py"  # where the loader writes the program before running it
CODE_TMPFS_MB = 5                 # /sandbox: room for MAX_CODE_CHARS of UTF-8, nothing more

# Runs as `python -c` in every container. Reads the program from stdin and
# writes it to CODE_PATH (for tracebacks, inspect, and multiprocessing's spawn,
# which re-runs the main file in each child), writes one NUL byte to stdout to
# prove it got this far (the host strips it), then runs the program as __main__
# in a fresh module. Nothing of the program runs before the NUL, so the program
# cannot forge it.
LOADER = r'''
import sys, types
src = sys.stdin.buffer.read().decode("utf-8")
sys.stdin.close()
sys.stdin = open("/dev/null")               # input() raises EOFError, as with no stdin
path = "%(path)s"
with open(path, "w", encoding="utf-8") as f:
    f.write(src)
sys.stdout.write("\0"); sys.stdout.flush()
main = types.ModuleType("__main__")
main.__file__ = path
sys.modules["__main__"] = main              # so pickle/multiprocessing find user functions
sys.argv = [path]
def _hook(t, v, tb, _orig=sys.excepthook):
    while tb is not None and tb.tb_frame.f_code.co_filename == "<string>":
        tb = tb.tb_next                     # hide this loader's frame
    if v is not None:
        v = v.with_traceback(tb)            # the default hook prints v.__traceback__
    _orig(t, v, tb)
sys.excepthook = _hook
exec(compile(src, path, "exec"), main.__dict__)
''' % {"path": CODE_PATH}


class SandboxBusy(Exception):
    """Every sandbox slot stayed taken for QUEUE_WAIT_S; the caller should retry later."""


class _NotRunning(RuntimeError):
    """The container closed its streams before acknowledging the code: nothing ran."""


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


# --- containers ----------------------------------------------------------------

def _create(memory_mb: int):
    return _client().containers.create(
        image=IMAGE,
        command=["python", "-c", LOADER],
        stdin_open=True,                # with attach, docker-py also sets StdinOnce:
                                        # closing our side delivers EOF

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
        tmpfs={
            "/tmp": f"rw,size={TMPFS_MB}m,noexec,nosuid",
            # holds only the program itself, written there by the loader
            "/sandbox": f"rw,size={CODE_TMPFS_MB}m,noexec,nosuid,uid=1000,gid=1000,mode=0700",
        },
        # Docker mounts a writable 64 MB /dev/shm by default. multiprocessing
        # needs it for semaphores, so shrink it rather than remove it.
        shm_size="1m",

        # Output is read from the attach stream, capped by the host as it
        # arrives, so the daemon keeps no log: untrusted output never touches
        # the host's disk.
        log_config={"type": "none"},

        labels={OWNER_LABEL: f"{socket.gethostname()}:{os.getpid()}"},
    )


def _recv_exact(sock, n: int, deadline: float) -> bytes | None:
    """Read exactly n bytes, None at EOF. Raises TimeoutError past the deadline."""
    buf = bytearray()
    while len(buf) < n:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        chunk = sock.recv(min(n - len(buf), 1 << 16))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _execute(container, code: str, timeout_s: int, clock: _StageClock) -> Result:
    """Send `code` to a started container's loader; collect output and exit code."""
    attached = _client().api.attach_socket(
        container.id, params={"stdin": 1, "stdout": 1, "stderr": 1, "stream": 1}
    )
    sock = getattr(attached, "_sock", attached)
    out = {1: bytearray(), 2: bytearray()}
    acked = truncated = timed_out = False
    try:
        sock.settimeout(timeout_s)
        sock.sendall(code.encode("utf-8"))
        sock.shutdown(socket.SHUT_WR)   # EOF on the container's stdin
        clock.lap("deliver")

        # Docker multiplexes stdout/stderr: 8-byte header (stream id, size), payload.
        deadline = time.monotonic() + timeout_s
        ack_deadline = min(deadline, time.monotonic() + ACK_WAIT_S)
        try:
            while True:
                try:
                    header = _recv_exact(sock, 8, deadline if acked else ack_deadline)
                except TimeoutError:
                    if acked or time.monotonic() >= deadline:
                        raise
                    container.reload()
                    if container.status != "running":
                        raise _NotRunning("sandbox container exited before running the code")
                    ack_deadline = deadline  # alive, just slow to start: keep waiting
                    continue
                if header is None:
                    break
                stream, size = header[0], struct.unpack(">I", header[4:])[0]
                payload = _recv_exact(sock, size, deadline)
                if payload is None:
                    break
                if stream == 1 and not acked and payload:
                    if payload[:1] != b"\0":
                        raise RuntimeError("sandbox loader protocol violated")
                    acked, payload = True, payload[1:]
                buf = out.get(stream)
                if buf is None:
                    continue
                room = MAX_OUTPUT_BYTES - len(buf)
                if len(payload) > room:
                    truncated = True
                buf += payload[: max(room, 0)]
        except TimeoutError:
            timed_out = True
            try:
                container.kill()
            except docker.errors.APIError:
                pass  # already exited
    finally:
        response = getattr(attached, "_response", None)
        if response is not None:
            response.close()
        sock.close()
    clock.lap("run")

    if not acked and not timed_out:
        raise _NotRunning("sandbox container exited before running the code")

    exit_code = -1 if timed_out else container.wait(timeout=10)["StatusCode"]
    clock.lap("exit")
    return Result(
        stdout=out[1].decode("utf-8", "replace"),
        stderr=out[2].decode("utf-8", "replace"),
        exit_code=exit_code,
        timed_out=timed_out,
        truncated=truncated,
    )


# --- background removal ----------------------------------------------------------

_trash: queue.Queue = queue.Queue()


def _remove(container) -> None:
    try:
        container.remove(force=True)
    except docker.errors.NotFound:
        pass
    except docker.errors.DockerException:
        pass  # daemon gone; the next pool start reaps it by label


def _take_out_trash() -> None:
    while True:
        _remove(_trash.get())
        _trash.task_done()


threading.Thread(target=_take_out_trash, name="sandbox-remover", daemon=True).start()


def _discard(container) -> None:
    """Remove a used container off the request path. It has already exited or
    been killed, so it holds no CPU or memory while it waits."""
    _trash.put(container)


# --- warm pool ---------------------------------------------------------------------

def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _reap_orphans() -> None:
    """Remove containers left behind by a process on this host that has died."""
    me = socket.gethostname()
    for c in _client().containers.list(all=True, filters={"label": OWNER_LABEL}):
        host, _, pid = c.labels.get(OWNER_LABEL, "").rpartition(":")
        if host == me and pid.isdigit() and not _pid_alive(int(pid)):
            _remove(c)


class _Pool:
    """Started containers waiting for code, refilled by one worker per slot.

    When the pool is empty but a refill is already in flight, take() waits for
    it (up to POOL_WAIT_S) instead of letting the caller start a competing cold
    container: the in-flight one will be ready sooner than a new one, and two
    creates at once only slow each other down.
    """

    def __init__(self, size: int, memory_mb: int):
        self.size = size
        self.memory_mb = memory_mb
        self.last_error: Exception | None = None
        self._idle: collections.deque = collections.deque()
        self._in_flight = 0       # containers being created + started right now
        self._failing = False     # last refill attempt failed (daemon down, no image)
        self._cv = threading.Condition()
        self._workers: list[threading.Thread] = []
        self._closed = False

    def start(self) -> None:
        with self._cv:
            if self._workers or self.size <= 0 or self._closed:
                return
            self._workers = [
                threading.Thread(target=self._fill, args=(i == 0,), name=f"sandbox-pool-{i}", daemon=True)
                for i in range(self.size)
            ]
            for worker in self._workers:
                worker.start()

    def take(self, wait: float = 0.0):
        """An idle started container, or None. If none is idle and the pool is
        refilling, wait up to `wait` seconds for one."""
        with self._cv:
            # An active, healthy pool that is empty is always refilling (a worker
            # may just not have woken yet), so wait for it.
            if not self._idle and wait > 0 and self._workers and not self._failing:
                self._cv.wait_for(lambda: self._idle or self._closed, wait)
            if not self._idle:
                return None
            container = self._idle.popleft()
            self._cv.notify_all()
            return container

    def idle(self) -> int:
        with self._cv:
            return len(self._idle)

    def wait_full(self, timeout: float) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: len(self._idle) >= self.size or self._closed, timeout)

    def _fill(self, reap: bool) -> None:
        if reap:
            try:
                _reap_orphans()
            except docker.errors.DockerException as e:
                self.last_error = e
        backoff = 0.5
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closed or len(self._idle) + self._in_flight < self.size)
                if self._closed:
                    return
                self._in_flight += 1
            try:
                container = _create(self.memory_mb)
                container.start()
            except docker.errors.DockerException as e:
                # Daemon down or image missing: requests go cold and report it;
                # keep retrying quietly with backoff.
                with self._cv:
                    self._in_flight -= 1
                    self._failing = True
                    self.last_error = e
                    self._cv.notify_all()
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            backoff = 0.5
            with self._cv:
                self._in_flight -= 1
                self._failing = False
                if self._closed:
                    _remove(container)
                    return
                self._idle.append(container)
                self._cv.notify_all()

    def close(self) -> None:
        with self._cv:
            self._closed = True
            idle, self._idle = list(self._idle), collections.deque()
            self._cv.notify_all()
        for container in idle:
            _remove(container)


_pool = _Pool(POOL_SIZE, DEFAULT_MEMORY_MB)


def start_pool() -> None:
    """Begin filling the warm pool now rather than on the first request."""
    _pool.start()


@atexit.register
def _shutdown() -> None:
    _pool.close()
    while True:
        try:
            _remove(_trash.get_nowait())
        except queue.Empty:
            break


# --- entry point -------------------------------------------------------------------

def run_code(
    code: str,
    timeout_s: int = 5,
    memory_mb: int = DEFAULT_MEMORY_MB,
    stages: dict[str, float] | None = None,
) -> Result:
    """Run `code` in a fresh sandbox.

    If `stages` is given, it is filled with seconds per stage, used by bench/:
    queue, then "pool" (warm) or "create" + "start" (cold), then deliver, run,
    exit. Container removal happens in the background and is not a stage.
    """
    if len(code) > MAX_CODE_CHARS:
        raise ValueError(f"code is {len(code)} characters; the limit is {MAX_CODE_CHARS}")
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
    if memory_mb == _pool.memory_mb:
        _pool.start()
        container = _pool.take(wait=POOL_WAIT_S)
        if container is not None:
            clock.lap("pool")
            try:
                return _execute(container, code, timeout_s, clock)
            except _NotRunning:
                pass  # died while idle and nothing ran; do it cold instead
            finally:
                _discard(container)

    container = _create(memory_mb)
    clock.lap("create")
    try:
        container.start()
        clock.lap("start")
        return _execute(container, code, timeout_s, clock)
    finally:
        _discard(container)
