"""
Per-syscall cost of the seccomp filter, measured inside the container.

Container start-up varies by tens of milliseconds, which would swamp a filter
cost of nanoseconds, so this times a tight syscall loop *inside* one sandbox
per sample and compares profiles. Python's per-call overhead is the same under
every profile, so differences between profiles are the filter's cost.

CPU time (process_time) is used, not wall time: the sandbox is capped at 0.5
CPU, and throttling would otherwise add 100 ms quantization to the wall clock.

    python bench/syscall_overhead.py
"""

import argparse
import json
import random

from _common import PROFILES, bypass_pool, environment, env_block, pct, runner, save, summary, use_profile

CALLS = 1_000_000
WORKLOADS = {
    "getppid": "os.getppid()",       # near-zero kernel work: worst case for relative overhead
    "stat": 'os.stat("/sandbox")',   # newfstatat: a typical file syscall
}
PROGRAM = """
import os, time, json
N = {calls}
def bench():
    t = time.process_time_ns()
    for _ in range(N):
        {stmt}
    return (time.process_time_ns() - t) / N
bench()  # warm up
print(json.dumps(min(bench() for _ in range(3))))
"""


def sample(profile: str, workload: str) -> float:
    use_profile(profile)
    code = PROGRAM.format(calls=CALLS, stmt=WORKLOADS[workload])
    r = runner.run_code(code, timeout_s=30)
    assert r.exit_code == 0, (profile, workload, r.stderr)
    return json.loads(r.stdout)


def main() -> None:
    bypass_pool()  # each sample must run under the profile being measured
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=15, help="sandboxes per (profile, workload)")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    jobs = [(p, w) for p in PROFILES for w in WORKLOADS] * args.n
    rng.shuffle(jobs)
    ns = {w: {p: [] for p in PROFILES} for w in WORKLOADS}
    for i, (p, w) in enumerate(jobs, 1):
        ns[w][p].append(sample(p, w))
        if i % 10 == 0:
            print(f"  {i}/{len(jobs)}", flush=True)

    env = environment()
    md = [f"# seccomp cost per syscall ({CALLS:,} calls per sample, {args.n} sandboxes per cell)\n",
          env_block(env), "",
          "ns per call including Python loop overhead (best of 3 inside each sandbox), median and p95 across sandboxes.\n"]
    for w, stmt in WORKLOADS.items():
        md += [f"## `{stmt}`\n", "| seccomp profile | p50 ns | p95 ns | vs unconfined |", "|---|---:|---:|---:|"]
        free = pct(ns[w]["unconfined"], 50)
        for p in PROFILES:
            med = pct(ns[w][p], 50)
            md.append(f"| {p} | {med:.1f} | {pct(ns[w][p], 95):.1f} | {med - free:+.1f} ns ({(med - free) / free:+.1%}) |")
        md.append("")

    data = {
        "env": env,
        "params": {"n": args.n, "calls": CALLS, "seed": args.seed, "workloads": WORKLOADS},
        "summary_ns": {w: {p: summary(ns[w][p]) for p in PROFILES} for w in WORKLOADS},
        "raw_ns": ns,
    }
    save("syscall_overhead", data, "\n".join(md))


if __name__ == "__main__":
    main()
