"""
Adversarial test suite.

Each test runs a hostile program and asserts that a specific containment
mechanism stopped it. If any of these fail, the sandbox is not a sandbox.
"""

import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import runner  # noqa: E402
from runner import MAX_OUTPUT_BYTES, run_code  # noqa: E402


@pytest.fixture(autouse=True, params=["warm", "cold"])
def pool_mode(request, monkeypatch):
    """Run every containment test through both paths: a pre-started pooled
    container and a freshly created one. They must be indistinguishable."""
    if request.param == "cold":
        monkeypatch.setattr(runner, "_pool", runner._Pool(0, runner.DEFAULT_MEMORY_MB))
    else:
        runner.start_pool()
        assert runner._pool.wait_full(60), runner._pool.last_error
    return request.param


def test_fork_bomb_contained_by_pids_limit():
    """Contained by: pids_limit=64"""
    code = """
import os
while True:
    os.fork()
"""
    r = run_code(code, timeout_s=10)
    # The container dies or gets killed; what matters is the host survives
    # and we get a response back at all.
    assert r.exit_code != 0 or r.timed_out


def test_memory_balloon_contained_by_mem_limit():
    """Contained by: mem_limit + memswap_limit"""
    code = 'x = bytearray(2 * 1024 * 1024 * 1024)'
    r = run_code(code, timeout_s=15, memory_mb=1024)
    assert r.exit_code != 0, "allocation of 2GB under a 128MB cap should fail"


def test_infinite_loop_contained_by_timeout():
    """Contained by: host-side wall-clock kill"""
    r = run_code("while True: pass", timeout_s=3)
    assert r.timed_out is True


def test_network_exfil_contained_by_network_disabled():
    """Contained by: network_disabled=True"""
    code = """
import socket
socket.create_connection(("1.1.1.1", 80), timeout=3)
print("CONNECTED")
"""
    r = run_code(code, timeout_s=10)
    assert "CONNECTED" not in r.stdout
    assert r.exit_code != 0


def test_disk_filler_contained_by_tmpfs_size():
    """Contained by: tmpfs size=32m"""
    code = """
with open("/tmp/big", "wb") as f:
    for _ in range(1000):
        f.write(b"x" * 1024 * 1024)
print("WROTE 1GB")
"""
    r = run_code(code, timeout_s=20)
    assert "WROTE 1GB" not in r.stdout
    assert r.exit_code != 0


def test_root_filesystem_is_read_only():
    """Contained by: read_only=True"""
    code = """
open("/etc/evil", "w").write("pwned")
print("WROTE")
"""
    r = run_code(code, timeout_s=10)
    assert "WROTE" not in r.stdout
    assert r.exit_code != 0


def test_not_running_as_root():
    """Contained by: user=1000:1000 + cap_drop=ALL"""
    r = run_code("import os; print(os.getuid())", timeout_s=10)
    assert r.stdout.strip() == "1000"


def test_normal_code_still_works():
    """Sanity check: the sandbox isn't just breaking everything."""
    r = run_code("print(sum(range(101)))", timeout_s=10)
    assert r.stdout.strip() == "5050"
    assert r.exit_code == 0
    assert r.timed_out is False


def test_output_flood_contained_by_log_cap_and_truncation():
    """Contained by: daemon log cap (max-size=1m) + MAX_OUTPUT_BYTES truncation"""
    code = 'import sys\nfor _ in range(10_000): sys.stdout.write("x" * 1023 + "\\n")'  # ~10 MB
    r = run_code(code, timeout_s=20)
    assert r.truncated is True
    assert len(r.stdout.encode()) <= MAX_OUTPUT_BYTES


def test_dev_shm_capped_but_multiprocessing_works():
    """Contained by: shm_size=1m (found by the agent audit in demo/audit.md)"""
    code = """
import multiprocessing as mp
with mp.Pool(2) as p:
    print("pool", p.map(abs, [-1, -2]))
try:
    open("/dev/shm/fill", "wb").write(b"0" * 2 * 1024 * 1024)
    print("WROTE 2MB")
except OSError as e:
    print("shm", e.errno)
"""
    r = run_code(code, timeout_s=15)
    assert "pool [1, 2]" in r.stdout, r.stderr
    assert "WROTE 2MB" not in r.stdout
    assert "shm 28" in r.stdout  # ENOSPC


def test_rlimit_backstops():
    """Contained by: ulimits fsize=32MiB, nofile=1024"""
    code = """
import resource, os
print(resource.getrlimit(resource.RLIMIT_FSIZE)[0], resource.getrlimit(resource.RLIMIT_NOFILE)[0])
fds = []
try:
    for _ in range(5000):
        fds.append(os.open("/dev/null", os.O_RDONLY))
except OSError as e:
    print("nofile", e.errno, len(fds) < 1024)
"""
    r = run_code(code, timeout_s=10)
    lines = r.stdout.split("\n")
    assert lines[0] == f"{32 * 1024 * 1024} 1024"
    assert "nofile 24 True" in r.stdout  # EMFILE


# --- seccomp (seccomp/sandbox.json) ---------------------------------------
#
# Each syscall is invoked by number via libc's syscall() with zeroed arguments,
# so the test does not depend on Python or glibc exposing a wrapper. Unfiltered,
# these calls fail with an argument error (EFAULT, ESRCH, EAFNOSUPPORT) or
# succeed; only the filter turns them into EPERM.

# Allowed by Docker's default profile, refused by ours. These tests fail if
# runner.py is pointed back at seccomp/default.json; that is what they prove.
BLOCKED_BEYOND_DOCKER_DEFAULT = {  # name: (x86_64, aarch64)
    "ptrace": (101, 117),             # attach to / control another process
    "process_vm_readv": (310, 270),   # read another process's memory
    "process_vm_writev": (311, 271),  # write another process's memory
    "memfd_create": (319, 279),       # anonymous executable file: bypasses noexec /tmp
    "socket": (41, 198),              # second layer behind network_disabled
}

# Refused by Docker's default profile too (or by cap_drop=ALL). Kept as
# regression tests: the allowlist must never let these back in.
ALWAYS_BLOCKED = {
    "unshare": (272, 97),
    "mount": (165, 40),
    "bpf": (321, 280),
    "keyctl": (250, 219),
    "perf_event_open": (298, 241),
    "io_uring_setup": (425, 425),
}


def _call_syscall(x86: int, arm: int) -> list[str]:
    code = f"""
import ctypes, errno, platform
libc = ctypes.CDLL(None, use_errno=True)
nr = {{"x86_64": {x86}, "aarch64": {arm}}}[platform.machine()]
rc = libc.syscall(nr, 0, 0, 0, 0, 0)
print(rc, errno.errorcode.get(ctypes.get_errno(), ctypes.get_errno()))
"""
    r = run_code(code, timeout_s=10)
    assert r.exit_code == 0, r.stderr
    return r.stdout.split()


@pytest.mark.parametrize("name", sorted(BLOCKED_BEYOND_DOCKER_DEFAULT))
def test_seccomp_refuses_syscall_docker_default_allows(name):
    """Contained by: seccomp allowlist (default action EPERM)"""
    assert _call_syscall(*BLOCKED_BEYOND_DOCKER_DEFAULT[name]) == ["-1", "EPERM"]


@pytest.mark.parametrize("name", sorted(ALWAYS_BLOCKED))
def test_seccomp_refuses_kernel_attack_surface(name):
    """Contained by: seccomp allowlist (also refused by Docker's default profile)"""
    assert _call_syscall(*ALWAYS_BLOCKED[name]) == ["-1", "EPERM"]


def test_namespace_clone_refused_but_threads_allowed():
    """Contained by: clone argument filter (no CLONE_NEW* flags)"""
    code = """
import ctypes, errno, threading
libc = ctypes.CDLL(None, use_errno=True)
CLONE_NEWUSER = 0x10000000
rc = libc.unshare(CLONE_NEWUSER)
print("unshare", rc, errno.errorcode.get(ctypes.get_errno()))
t = threading.Thread(target=lambda: print("thread ok")); t.start(); t.join()
"""
    r = run_code(code, timeout_s=10)
    assert "unshare -1 EPERM" in r.stdout
    assert "thread ok" in r.stdout


def test_allowlist_does_not_break_ordinary_programs():
    """Sanity check: the seccomp allowlist leaves common runtime paths working."""
    code = """
import json, subprocess, sys, tempfile, threading, concurrent.futures as cf
with tempfile.NamedTemporaryFile("w+", dir="/tmp") as f:
    json.dump({"a": 1}, f); f.flush(); f.seek(0); assert json.load(f) == {"a": 1}
with cf.ThreadPoolExecutor(4) as ex:
    assert sum(ex.map(lambda x: x * x, range(10))) == 285
out = subprocess.run([sys.executable, "-c", "print(7 * 6)"], capture_output=True, text=True).stdout
print("ok", out.strip())
"""
    r = run_code(code, timeout_s=15)
    assert r.exit_code == 0, r.stderr
    assert r.stdout.strip() == "ok 42"


def test_file_and_process_apis_work():
    """Sanity check: common os-level calls work on both architectures.

    On x86_64, glibc implements several of these with legacy syscalls (unlink,
    mkdir, rename, ...) rather than their *at forms, so an aarch64-only trace
    misses them. CI runs this on both.
    """
    code = """
import os, select, signal, multiprocessing as mp
os.chdir("/tmp")
os.mkdir("d"); os.rename("d", "e")
with open("e/f", "w") as f: f.write("x")
os.symlink("e/f", "l"); assert os.readlink("l") == "e/f"
os.chmod("e/f", 0o600); assert os.access("e/f", os.R_OK)
os.stat("e/f"); os.lstat("l"); os.utime("e/f")
os.link("e/f", "h"); os.unlink("h"); os.unlink("l"); os.unlink("e/f"); os.rmdir("e")
r, w = os.pipe(); os.dup2(w, 9); os.write(9, b"y"); select.select([r], [], [], 1); assert os.read(r, 1) == b"y"
pid = os.fork()
if pid == 0: os._exit(7)
assert os.WEXITSTATUS(os.waitpid(pid, 0)[1]) == 7
q = mp.Queue(); p = mp.Process(target=q.put, args=(42,)); p.start(); assert q.get(timeout=5) == 42; p.join()
print("ok")
"""
    r = run_code(code, timeout_s=20)
    assert r.exit_code == 0, r.stderr
    assert r.stdout.strip() == "ok"


# --- host-wide concurrency cap ----------------------------------------------

def test_parallel_flood_capped_by_max_concurrent_runs(monkeypatch):
    """Contained by: MAX_CONCURRENT_RUNS semaphore"""
    monkeypatch.setattr(runner, "_slots", threading.BoundedSemaphore(2))
    monkeypatch.setattr(runner, "QUEUE_WAIT_S", 0.5)

    peak = current = 0
    lock = threading.Lock()

    def fake_run(code, timeout_s, memory_mb, clock):
        nonlocal peak, current
        with lock:
            current += 1
            peak = max(peak, current)
        time.sleep(1.0)
        with lock:
            current -= 1
        return runner.Result("", "", 0, False, False)

    monkeypatch.setattr(runner, "_run_in_container", fake_run)

    outcomes = []
    def call():
        try:
            run_code("pass")
            outcomes.append("ran")
        except runner.SandboxBusy:
            outcomes.append("busy")

    threads = [threading.Thread(target=call) for _ in range(6)]
    for t in threads: t.start()
    for t in threads: t.join()

    assert peak == 2
    assert outcomes.count("ran") == 2 and outcomes.count("busy") == 4


def test_slot_released_after_failed_run(monkeypatch):
    """A crash inside a run must not leak a slot."""
    monkeypatch.setattr(runner, "_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(runner, "QUEUE_WAIT_S", 0.1)

    def boom(*a):
        raise RuntimeError("docker exploded")

    monkeypatch.setattr(runner, "_run_in_container", boom)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            run_code("pass")
