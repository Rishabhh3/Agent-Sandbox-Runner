# Cold start: `print(1)`, 100 runs per profile

- **date**: 2026-12-17T14:05:05+00:00
- **host**: Darwin arm64, Apple M4
- **docker**: 29.1.3
- **docker_os**: Docker Desktop, kernel 6.12.54-linuxkit, 10 CPUs, aarch64
- **python_host**: 3.14.3

## End to end (ms)

| seccomp profile | p50 | p95 | min | max |
|---|---:|---:|---:|---:|
| sandbox | 117.2 | 132.8 | 105.1 | 161.2 |
| docker-default | 132.7 | 170.7 | 117.8 | 239.7 |
| unconfined | 112.7 | 133.0 | 98.0 | 156.6 |

p50 relative to the `sandbox` profile: docker-default +15.5 ms, unconfined -4.5 ms

## Where the time goes (`sandbox` profile, ms)

| stage | p50 | p95 | share of p50 total | what happens |
|---|---:|---:|---:|---|
| queue | 0.0 | 0.0 | 0% | wait for a concurrency slot |
| create | 46.8 | 57.7 | 40% | Docker API: create container (config, seccomp, mounts) |
| start | 47.6 | 56.1 | 41% | Docker API: start (namespaces, cgroups, seccomp install, tini) |
| deliver | 2.6 | 4.0 | 2% | attach, write code to the loader's stdin |
| run | 16.1 | 20.7 | 14% | interpreter finishes starting, runs the code, output streams back |
| exit | 3.0 | 4.1 | 3% | Docker API: collect exit code |
