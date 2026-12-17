# seccomp cost per syscall (1,000,000 calls per sample, 15 sandboxes per cell)

- **date**: 2026-12-17T09:32:41+00:00
- **host**: Darwin arm64, Apple M4
- **docker**: 29.1.3
- **docker_os**: Docker Desktop, kernel 6.12.54-linuxkit, 10 CPUs, aarch64
- **python_host**: 3.14.3

ns per call including Python loop overhead (best of 3 inside each sandbox), median and p95 across sandboxes.

## `os.getppid()`

| seccomp profile | p50 ns | p95 ns | vs unconfined |
|---|---:|---:|---:|
| sandbox | 152.3 | 160.4 | +22.8 ns (+17.7%) |
| docker-default | 151.2 | 162.0 | +21.8 ns (+16.8%) |
| unconfined | 129.4 | 138.9 | +0.0 ns (+0.0%) |

## `os.stat("/sandbox")`

| seccomp profile | p50 ns | p95 ns | vs unconfined |
|---|---:|---:|---:|
| sandbox | 519.9 | 536.4 | +21.4 ns (+4.3%) |
| docker-default | 523.3 | 539.2 | +24.9 ns (+5.0%) |
| unconfined | 498.4 | 515.6 | +0.0 ns (+0.0%) |
