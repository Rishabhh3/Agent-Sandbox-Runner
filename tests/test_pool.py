"""
Warm pool tests: pre-started containers must be exactly as disposable and as
isolated as cold ones, and the pool must clean up after itself.
"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import runner  # noqa: E402
from runner import run_code  # noqa: E402


@pytest.fixture
def warm():
    runner.start_pool()
    assert runner._pool.wait_full(60), runner._pool.last_error


def run_warm(code, **kw):
    assert runner._pool.wait_full(60)
    stages = {}
    r = run_code(code, stages=stages, **kw)
    assert "pool" in stages, "expected a pooled container"
    return r


def test_default_memory_uses_pool_and_other_memory_does_not(warm):
    stages = {}
    run_code("pass", stages=stages)
    assert "pool" in stages and "create" not in stages
    stages = {}
    run_code("pass", memory_mb=512, stages=stages)
    assert "create" in stages and "pool" not in stages


def test_pooled_containers_are_single_use(warm):
    """Nothing one program leaves behind is visible to the next."""
    a = run_warm('import socket; open("/tmp/marker", "w").write("x"); print(socket.gethostname())')
    b = run_warm('import os, socket; print(socket.gethostname(), os.path.exists("/tmp/marker"))')
    host_b, marker = b.stdout.split()
    assert a.stdout.strip() != host_b
    assert marker == "False"


def test_dead_pooled_container_falls_back_to_cold(warm):
    victim = runner._pool._idle[0]  # the next one take() will hand out
    victim.kill()
    victim.wait(timeout=10)
    stages = {}
    r = run_code("print('still works')", stages=stages)
    assert r.stdout == "still works\n" and r.exit_code == 0
    assert "pool" in stages and "create" in stages  # took the dead one, then went cold


def test_empty_pool_waits_for_refill_instead_of_going_cold():
    """A request that finds the pool empty while a refill is in flight takes
    that container rather than starting a competing cold one."""
    pool = runner._Pool(1, runner.DEFAULT_MEMORY_MB)
    pool.start()
    try:
        assert pool.wait_full(60)
        first = pool.take()
        assert first is not None
        assert pool.take() is None                  # nothing idle, and no waiting asked for
        second = pool.take(wait=10)                 # the refill started when we took `first`
        assert second is not None and second.id != first.id
        for c in (first, second):
            runner._remove(c)
    finally:
        pool.close()


def test_traceback_looks_like_a_plain_script(warm):
    r = run_warm("x = 1\n1 / 0\n")
    assert '"<string>"' not in r.stderr  # the loader's own frame is hidden
    assert 'File "/sandbox/main.py", line 2, in <module>' in r.stderr
    assert r.stderr.rstrip().endswith("ZeroDivisionError: division by zero")


def test_syntax_error_reported_like_a_plain_script(warm):
    r = run_warm("def (:\n")
    assert r.exit_code == 1
    assert 'File "/sandbox/main.py", line 1' in r.stderr and "SyntaxError" in r.stderr
    assert "Traceback" not in r.stderr


def test_stdin_is_empty(warm):
    r = run_warm("input()")
    assert "EOFError" in r.stderr


def test_main_guard_and_pickling_work(warm):
    code = """
import multiprocessing as mp
def sq(x): return x * x
if __name__ == "__main__":
    with mp.Pool(2) as p:
        print(p.map(sq, range(4)))
"""
    assert run_warm(code).stdout == "[0, 1, 4, 9]\n"


def test_spawn_start_method_works(warm):
    """spawn re-runs the main file in each child, so it must exist on disk."""
    code = """
import multiprocessing as mp
def sq(x): return x * x
if __name__ == "__main__":
    with mp.get_context("spawn").Pool(2) as p:
        print(p.map(sq, range(4)))
"""
    r = run_warm(code, timeout_s=20)
    assert r.stdout == "[0, 1, 4, 9]\n", r.stderr


def test_largest_allowed_program_runs(warm):
    """MAX_CODE_CHARS of 4-byte UTF-8 must fit in the /sandbox tmpfs."""
    prefix, suffix = 'x = "', '"; print(len(x))'
    n = runner.MAX_CODE_CHARS - len(prefix) - len(suffix)
    r = run_warm(prefix + "\U0001F600" * n + suffix, timeout_s=20)
    assert r.stdout == f"{n}\n", r.stderr


def test_code_size_limit():
    with pytest.raises(ValueError):
        run_code("#" * (runner.MAX_CODE_CHARS + 1))


def test_daemon_keeps_no_logs(warm):
    """Output only travels over the attach stream; nothing is written to the host disk."""
    container = runner._pool._idle[0]
    container.reload()
    assert container.attrs["HostConfig"]["LogConfig"]["Type"] == "none"


def test_used_containers_are_removed(warm):
    for _ in range(3):
        run_code("pass")
    runner._trash.join()
    assert runner._pool.wait_full(60)  # no refill mid-creation while we look
    me = f"{runner.socket.gethostname()}:{runner.os.getpid()}"
    mine = runner._client().containers.list(all=True, filters={"label": f"{runner.OWNER_LABEL}={me}"})
    idle_ids = {c.id for c in runner._pool._idle}
    assert {c.id for c in mine} <= idle_ids  # only idle pool containers remain


def test_closing_a_pool_removes_its_idle_containers():
    pool = runner._Pool(1, runner.DEFAULT_MEMORY_MB)
    pool.start()
    assert pool.wait_full(60)
    (container,) = list(pool._idle)
    pool.close()
    import docker.errors
    with pytest.raises(docker.errors.NotFound):
        runner._client().containers.get(container.id)


def test_orphans_from_dead_processes_are_reaped():
    import socket
    client = runner._client()
    orphan = client.containers.create(runner.IMAGE, command=["true"],
                                      labels={runner.OWNER_LABEL: f"{socket.gethostname()}:999999999"})
    other_host = client.containers.create(runner.IMAGE, command=["true"],
                                          labels={runner.OWNER_LABEL: "some-other-host:999999999"})
    try:
        runner._reap_orphans()
        import docker.errors
        with pytest.raises(docker.errors.NotFound):
            client.containers.get(orphan.id)
        client.containers.get(other_host.id)  # not ours to judge: left alone
    finally:
        other_host.remove(force=True)
