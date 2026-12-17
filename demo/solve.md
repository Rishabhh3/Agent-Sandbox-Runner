# Demo: Solving a problem by running code

A real, unedited Claude Code session (`claude-opus-5-5`), recorded with [`demo/run_demo.py`](run_demo.py). Every built-in tool was disabled, so the sandbox's `run_python` MCP tool was the agent's only way to execute anything.

- **Tool calls:** 1
- **Turns:** 2
- **Wall time:** 9s

## Prompt

> Find the first 10-digit prime number that appears as consecutive digits in the decimal expansion of e. Work it out by running code with the run_python tool rather than recalling an answer, and report the prime and the digit position where it starts.

## Session

**→ `run_python`**

```python
from decimal import Decimal, getcontext
getcontext().prec = 1100
# compute e via series with integers
N=1000+20
M=10**N
s=0; t=M; k=0
while t:
    s+=t; k+=1; t//=k
d=str(s)  # "2718..."
def isprime(n):
    if n<2: return False
    for p in [2,3,5,7,11,13,17,19,23,29,31,37]:
        if n%p==0: return n==p
    dd=n-1; r=0
    while dd%2==0: dd//=2; r+=1
    for a in [2,3,5,7,11,13,17,19,23,29,31,37]:
        x=pow(a,dd,n)
        if x in (1,n-1): continue
        for _ in range(r-1):
            x=x*x%n
            if x==n-1: break
        else: return False
    return True
print(d[:30])
frac=d[1:]
for i in range(len(frac)-10-20):
    w=frac[i:i+10]
    if w[0]!='0' and isprime(int(w)):
        print(w, "starts at decimal digit", i+1, "(digits after the point)")
        break
```

**← sandbox** (exit 0, 0.24s round trip)

stdout:
```
271828182845904523536028747135
7427466391 starts at decimal digit 99 (digits after the point)
```

The first 10-digit prime in the decimal expansion of e is **7427466391**. It starts at the **99th digit after the decimal point**, so it covers digits 99 to 108.

How I found it:
- I calculated e to about 1,000 digits using its standard series (the sum of 1/k!), with exact integer arithmetic so there was no rounding error. The first 30 digits came out as `2.71828182845904523536028747135`, which matches the known value.
- I then checked every run of 10 consecutive digits after the decimal point, in order, and stopped at the first prime. I skipped runs that start with 0, because those aren't true 10-digit numbers.
- The primality test I used (Miller–Rabin with the first 12 primes as bases) gives a certain answer for numbers this size, not just a probable one.

If you count the leading "2" as digit 1, the prime starts at position 100.
