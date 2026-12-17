# Cold start: `print(1)`, 100 runs per profile

- **date**: 2026-12-17T09:28:19+00:00
- **host**: Darwin arm64, Apple M4
- **docker**: 29.1.3
- **docker_os**: Docker Desktop, kernel 6.12.54-linuxkit, 10 CPUs, aarch64
- **python_host**: 3.14.3

## End to end (ms)

| seccomp profile | p50 | p95 | min | max |
|---|---:|---:|---:|---:|
| sandbox | 136.3 | 207.5 | 116.0 | 303.6 |
| docker-default | 153.0 | 206.2 | 133.6 | 240.7 |
| unconfined | 135.4 | 181.8 | 114.3 | 216.7 |

p50 relative to the `sandbox` profile: docker-default +16.7 ms, unconfined -0.9 ms

## Where the time goes (`sandbox` profile, ms)

| stage | p50 | p95 | share of p50 total | what happens |
|---|---:|---:|---:|---|
| queue | 0.0 | 0.0 | 0% | wait for a concurrency slot |
| setup | 0.4 | 0.7 | 0% | write code to a host temp dir |
| create | 38.7 | 59.4 | 29% | Docker API: create container (config, seccomp, mounts) |
| start | 51.4 | 82.1 | 38% | Docker API: start (namespaces, cgroups, tini) |
| wait | 19.0 | 36.3 | 14% | Python interpreter starts, runs, exits |
| logs | 11.6 | 19.5 | 9% | two Docker API calls: stdout, stderr |
| remove | 12.6 | 21.6 | 9% | Docker API: remove container + temp dir |
