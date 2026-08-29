import json, math, os, random, re, subprocess, sys, tempfile, time
print("start", file=sys.stderr)
print(json.dumps({"x": [math.sqrt(i) for i in range(1000)][:3]}))
print(re.findall(r"\d+", "a1b22c333"), random.random())
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "f.txt")
    open(p, "w").write("hello" * 1000)
    print(len(open(p).read()))
    print(sorted(os.listdir(d)))
subprocess.run([sys.executable, "-c", "print('child ok')"], check=True)
time.sleep(0.05)
print("done")
