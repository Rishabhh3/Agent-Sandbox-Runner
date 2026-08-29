from runner import run_code

CODE = 'x = bytearray(512*1024*1024); print("ALLOCATED")'

for cap in (1024, 128):
    r = run_code(CODE, timeout_s=20, memory_mb=cap)
    print(f"cap={cap:>5}MB  exit={r.exit_code:>4}  stdout={r.stdout.strip()!r}")