# seccomp cost per syscall (1,000,000 calls per sample, 15 sandboxes per cell)

- **date**: 2026-12-17T14:09:51+00:00
- **host**: Darwin arm64, Apple M4
- **docker**: 29.1.3
- **docker_os**: Docker Desktop, kernel 6.12.54-linuxkit, 10 CPUs, aarch64
- **python_host**: 3.14.3

ns per call including Python loop overhead (best of 3 inside each sandbox), median and p95 across sandboxes.

## `os.getppid()`

| seccomp profile | p50 ns | p95 ns | vs unconfined |
|---|---:|---:|---:|
| sandbox | 157.4 | 161.8 | +22.3 ns (+16.5%) |
| docker-default | 157.5 | 160.9 | +22.5 ns (+16.6%) |
| unconfined | 135.1 | 138.0 | +0.0 ns (+0.0%) |

## `os.stat("/sandbox")`

| seccomp profile | p50 ns | p95 ns | vs unconfined |
|---|---:|---:|---:|
| sandbox | 487.9 | 522.3 | +25.4 ns (+5.5%) |
| docker-default | 484.9 | 506.6 | +22.4 ns (+4.8%) |
| unconfined | 462.5 | 495.0 | +0.0 ns (+0.0%) |
