# Warm pool vs cold start: `print(1)`, 100 runs per path

- **date**: 2026-12-17T14:13:51+00:00
- **host**: Darwin arm64, Apple M4
- **docker**: 29.1.3
- **docker_os**: Docker Desktop, kernel 6.12.54-linuxkit, 10 CPUs, aarch64
- **python_host**: 3.14.3
- **pool size**: 2

## Latency per path (ms)

| path | p50 | p95 | min | max |
|---|---:|---:|---:|---:|
| cold | 143.1 | 176.3 | 120.8 | 227.2 |
| warm | 30.2 | 46.5 | 21.6 | 66.3 |

Warm p50 is 4.7x faster (112.9 ms saved).

## Where the warm time goes (ms)

| stage | p50 | p95 | what happens |
|---|---:|---:|---|
| queue | 0.0 | 0.0 | wait for a concurrency slot |
| pool | 0.0 | 0.0 | take a started container from the pool |
| deliver | 4.0 | 6.9 | attach, write code to the loader's stdin |
| run | 22.1 | 33.4 | run the code, stream output back, process exits |
| exit | 3.4 | 6.7 | Docker API: collect exit code |

## Back-to-back burst: 100 requests, no pause

| | p50 ms | p95 ms | requests/s | served from pool |
|---|---:|---:|---:|---:|
| with pool | 71.7 | 148.7 | 11.6 | 100/100 |
| no pool | 127.6 | 148.4 | 7.7 | - |
