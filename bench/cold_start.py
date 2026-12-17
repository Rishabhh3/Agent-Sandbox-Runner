"""
Cold-start latency (no warm pool): how long one sandboxed `print(1)` takes end to end, where
that time goes, and whether the seccomp profile changes it.

Each iteration runs once under every seccomp configuration, in shuffled order,
so slow drift in the host (thermal, background load, Docker VM) lands on all
configurations equally instead of biasing whichever ran last.

    python bench/cold_start.py            # 100 runs per profile
    python bench/cold_start.py -n 20      # quick check
"""

import argparse
import random
import time

from _common import PROFILES, bypass_pool, environment, env_block, pct, runner, save, summary, use_profile

STAGES = ["queue", "create", "start", "deliver", "run", "exit"]
STAGE_NOTES = {
    "queue": "wait for a concurrency slot",
    "create": "Docker API: create container (config, seccomp, mounts)",
    "start": "Docker API: start (namespaces, cgroups, seccomp install, tini)",
    "deliver": "attach, write code to the loader's stdin",
    "run": "interpreter finishes starting, runs the code, output streams back",
    "exit": "Docker API: collect exit code",
}
CODE = "print(1)"


def one_run(profile: str) -> tuple[float, dict[str, float]]:
    use_profile(profile)
    stages: dict[str, float] = {}
    t = time.perf_counter()
    r = runner.run_code(CODE, timeout_s=10, stages=stages)
    total = time.perf_counter() - t
    assert r.exit_code == 0 and r.stdout == "1\n", (profile, r)
    return total, stages


def main() -> None:
    # Pooled containers keep the seccomp profile they were created with, so the
    # pool is bypassed here: every run creates its container under the profile
    # being measured. See warm_pool.py for the pooled path.
    bypass_pool()
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=100, help="measured runs per profile")
    ap.add_argument("--warmup", type=int, default=5, help="discarded runs per profile")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    names = list(PROFILES)

    for _ in range(args.warmup):
        for p in names:
            one_run(p)

    totals = {p: [] for p in names}
    stages = {p: {s: [] for s in STAGES} for p in names}
    for i in range(args.n):
        order = names[:]
        rng.shuffle(order)
        for p in order:
            total, st = one_run(p)
            totals[p].append(total)
            for s in STAGES:
                stages[p][s].append(st[s])
        if (i + 1) % 10 == 0:
            print(f"  {i + 1}/{args.n}", flush=True)

    env = environment()
    ms = lambda x: f"{x * 1000:.1f}"  # noqa: E731

    md = [f"# Cold start: `{CODE}`, {args.n} runs per profile\n", env_block(env), ""]
    md += ["## End to end (ms)\n", "| seccomp profile | p50 | p95 | min | max |", "|---|---:|---:|---:|---:|"]
    for p in names:
        s = summary(totals[p])
        md.append(f"| {p} | {ms(s['p50'])} | {ms(s['p95'])} | {ms(s['min'])} | {ms(s['max'])} |")

    base = pct(totals["sandbox"], 50)
    md += ["", "p50 relative to the `sandbox` profile: " + ", ".join(
        f"{p} {(pct(totals[p], 50) - base) * 1000:+.1f} ms" for p in names if p != "sandbox"), ""]

    md += ["## Where the time goes (`sandbox` profile, ms)\n",
           "| stage | p50 | p95 | share of p50 total | what happens |", "|---|---:|---:|---:|---|"]
    stage_p50 = {s: pct(stages["sandbox"][s], 50) for s in STAGES}
    denom = sum(stage_p50.values())
    for s in STAGES:
        md.append(f"| {s} | {ms(stage_p50[s])} | {ms(pct(stages['sandbox'][s], 95))} | "
                  f"{stage_p50[s] / denom:.0%} | {STAGE_NOTES[s]} |")
    md.append("")

    data = {
        "env": env,
        "params": {"n": args.n, "warmup": args.warmup, "seed": args.seed, "code": CODE},
        "summary_s": {p: summary(totals[p]) for p in names},
        "stage_summary_s": {p: {s: summary(stages[p][s]) for s in STAGES} for p in names},
        "raw_s": {"total": totals, "stages": stages},
    }
    save("cold_start", data, "\n".join(md))


if __name__ == "__main__":
    main()
