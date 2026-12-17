"""Shared helpers for the benchmarks: environment capture, percentiles, output."""

import json
import platform
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "bench" / "results"
sys.path.insert(0, str(ROOT))

import runner  # noqa: E402

# The three seccomp configurations compared throughout. The runner reads
# runner.SECCOMP_PROFILE at every create(), so swapping it switches profiles.
PROFILES = {
    "sandbox": runner.SECCOMP_PROFILE,                              # ours, 114 syscalls
    "docker-default": (ROOT / "seccomp/default.json").read_text(),  # Docker's, ~380
    "unconfined": "unconfined",                                     # no filter at all
}


def use_profile(name: str) -> None:
    runner.SECCOMP_PROFILE = PROFILES[name]


def bypass_pool() -> None:
    """Make every run create its own container. Needed whenever profiles are
    switched: a pooled container keeps the profile it was created with."""
    runner._pool = runner._Pool(0, runner.DEFAULT_MEMORY_MB)


def environment() -> dict:
    def sh(*cmd: str) -> str:
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    cpu = sh("sysctl", "-n", "machdep.cpu.brand_string") or platform.processor()
    return {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": f"{platform.system()} {platform.machine()}, {cpu}",
        "docker": sh("docker", "version", "--format", "{{.Server.Version}}"),
        "docker_os": sh("docker", "info", "--format",
                        "{{.OperatingSystem}}, kernel {{.KernelVersion}}, {{.NCPU}} CPUs, {{.Architecture}}"),
        "python_host": platform.python_version(),
    }


def pct(values: list[float], q: float) -> float:
    """q-th percentile (0-100), linear interpolation."""
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * q / 100
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summary(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": pct(values, 50),
        "p95": pct(values, 95),
        "min": min(values),
        "max": max(values),
        "mean": statistics.fmean(values),
    }


def save(name: str, data: dict, markdown: str) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")
    (RESULTS / f"{name}.md").write_text(markdown)
    print(markdown)
    print(f"wrote bench/results/{name}.json and .md")


def env_block(env: dict) -> str:
    return "\n".join(f"- **{k}**: {v}" for k, v in env.items())
