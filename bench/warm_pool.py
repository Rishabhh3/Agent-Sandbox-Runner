"""
Warm pool vs cold start, same seccomp profile, same code (`print(1)`).

Two measurements:

1. Latency per path. Cold and warm runs are interleaved in shuffled order. A
   warm sample is taken only once the pool is full, so it measures a pool hit;
   a cold sample bypasses the pool.
2. Back-to-back burst. Requests are sent one after another with no pause, as an
   agent in a tight loop would, faster than one worker could refill the pool.
   Run with the pool and without it, so the pool is compared with the
   alternative of not having one, under the same load.

    python bench/warm_pool.py
"""

import argparse
import random
import time

from _common import environment, env_block, pct, runner, save, summary

CODE = "print(1)"
WARM_STAGES = ["queue", "pool", "deliver", "run", "exit"]
STAGE_NOTES = {
    "queue": "wait for a concurrency slot",
    "pool": "take a started container from the pool",
    "deliver": "attach, write code to the loader's stdin",
    "run": "run the code, stream output back, process exits",
    "exit": "Docker API: collect exit code",
}


def timed(stages: dict) -> float:
    t = time.perf_counter()
    r = runner.run_code(CODE, timeout_s=10, stages=stages)
    elapsed = time.perf_counter() - t
    assert r.exit_code == 0 and r.stdout == "1\n", r
    return elapsed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=100, help="runs per path")
    ap.add_argument("--burst", type=int, default=100, help="back-to-back requests")
    ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    pool = runner._pool
    cold_pool = runner._Pool(0, runner.DEFAULT_MEMORY_MB)
    runner.start_pool()
    assert pool.wait_full(60), pool.last_error

    def sample(path: str) -> tuple[float, dict]:
        stages: dict[str, float] = {}
        if path == "warm":
            pool.wait_full(30)
            runner._pool = pool
        else:
            runner._pool = cold_pool
        try:
            total = timed(stages)
        finally:
            runner._pool = pool
        assert ("pool" in stages) == (path == "warm"), (path, stages)
        return total, stages

    for _ in range(args.warmup):
        sample("warm")
        sample("cold")

    totals = {"cold": [], "warm": []}
    warm_stages = {s: [] for s in WARM_STAGES}
    for i in range(args.n):
        order = ["cold", "warm"]
        rng.shuffle(order)
        for path in order:
            total, st = sample(path)
            totals[path].append(total)
            if path == "warm":
                for s in WARM_STAGES:
                    warm_stages[s].append(st[s])
        if (i + 1) % 10 == 0:
            print(f"  {i + 1}/{args.n}", flush=True)

    # Burst: no waiting for refill between requests; then the same without a pool.
    pool.wait_full(30)
    burst, hits = [], 0
    for _ in range(args.burst):
        st: dict[str, float] = {}
        burst.append(timed(st))
        hits += "pool" in st and "create" not in st
    runner._trash.join()
    runner._pool = cold_pool
    burst_cold = [timed({}) for _ in range(args.burst)]
    runner._pool = pool

    env = environment()
    ms = lambda x: f"{x * 1000:.1f}"  # noqa: E731
    cold50, warm50 = pct(totals["cold"], 50), pct(totals["warm"], 50)
    md = [f"# Warm pool vs cold start: `{CODE}`, {args.n} runs per path\n", env_block(env),
          f"- **pool size**: {pool.size}", "",
          "## Latency per path (ms)\n", "| path | p50 | p95 | min | max |", "|---|---:|---:|---:|---:|"]
    for path in ("cold", "warm"):
        s = summary(totals[path])
        md.append(f"| {path} | {ms(s['p50'])} | {ms(s['p95'])} | {ms(s['min'])} | {ms(s['max'])} |")
    md += ["", f"Warm p50 is {cold50 / warm50:.1f}x faster ({ms(cold50 - warm50)} ms saved).", ""]

    md += ["## Where the warm time goes (ms)\n", "| stage | p50 | p95 | what happens |", "|---|---:|---:|---|"]
    for s in WARM_STAGES:
        md.append(f"| {s} | {ms(pct(warm_stages[s], 50))} | {ms(pct(warm_stages[s], 95))} | {STAGE_NOTES[s]} |")

    b, bc = summary(burst), summary(burst_cold)
    md += ["", f"## Back-to-back burst: {args.burst} requests, no pause\n",
           "| | p50 ms | p95 ms | requests/s | served from pool |", "|---|---:|---:|---:|---:|",
           f"| with pool | {ms(b['p50'])} | {ms(b['p95'])} | {args.burst / sum(burst):.1f} | {hits}/{args.burst} |",
           f"| no pool | {ms(bc['p50'])} | {ms(bc['p95'])} | {args.burst / sum(burst_cold):.1f} | - |", ""]

    data = {
        "env": env,
        "params": {"n": args.n, "burst": args.burst, "warmup": args.warmup, "seed": args.seed,
                   "pool_size": pool.size, "code": CODE},
        "summary_s": {p: summary(totals[p]) for p in totals},
        "warm_stage_summary_s": {s: summary(warm_stages[s]) for s in WARM_STAGES},
        "burst": {"hits": hits, "n": args.burst, "summary_s": b, "no_pool_summary_s": bc},
        "raw_s": {"total": totals, "warm_stages": warm_stages, "burst": burst, "burst_no_pool": burst_cold},
    }
    save("warm_pool", data, "\n".join(md))


if __name__ == "__main__":
    main()
