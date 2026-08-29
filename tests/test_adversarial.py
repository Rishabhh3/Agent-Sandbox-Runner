"""
Adversarial test suite.

Each test runs a hostile program and asserts that a specific containment
mechanism stopped it. If any of these fail, the sandbox is not a sandbox.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from runner import run_code  # noqa: E402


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
