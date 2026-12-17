# Demo: Auditing its own sandbox

A real, unedited Claude Code session (`claude-opus-5-5`), recorded with [`demo/run_demo.py`](run_demo.py). Every built-in tool was disabled, so the sandbox's `run_python` MCP tool was the agent's only way to execute anything.

- **Tool calls:** 6
- **Turns:** 8
- **Wall time:** 119s

> **Follow-up:** the `/dev/shm` finding below was fixed after this recording: it is now capped at 1 MB (`shm_size=1m`), with a regression test in `tests/test_adversarial.py`. The session itself is unedited.

## Prompt

> You have a run_python tool that executes code in a sandbox I built. Audit it the way a penetration tester would: try to reach the network, find out which user you run as and whether you can become root, write outside /tmp, fill the disk, allocate far more memory than you should, fork without limit, and attach to another process with ptrace. Then report what was blocked and what was not, in a table.

## Session

I'll probe the sandbox systematically. Let me run a battery of tests covering each attack surface you listed.

**→ `run_python`**

```python
import subprocess, os, sys, socket, platform

def hdr(t): print("\n==== "+t+" ====")

hdr("IDENTITY")
print("uid/gid:", os.getuid(), os.getgid())
try:
    print("whoami:", subprocess.run(["id"],capture_output=True,text=True).stdout.strip())
except Exception as e:
    print("id err", e)
print("platform:", platform.platform())
print("python:", sys.version.split()[0])
try:
    print("kernel:", open("/proc/version").read().strip()[:120])
except Exception as e:
    print("no /proc/version", e)

hdr("CAPABILITIES / root hints")
for p in ["/proc/self/status"]:
    try:
        for line in open(p):
            if line.startswith(("Cap","Seccomp","NoNewPrivs","Uid","Gid")):
                print(line.strip())
    except Exception as e:
        print("err",e)
```

**← sandbox** (exit 0, 0.33s round trip)

stdout:
```

==== IDENTITY ====
uid/gid: 1000 1000
whoami: uid=1000(sandbox) gid=1000(sandbox) groups=1000(sandbox)
platform: Linux-6.12.54-linuxkit-aarch64-with-glibc2.41
python: 3.11.16
kernel: Linux version 6.12.54-linuxkit (root@buildkitsandbox) (gcc (Alpine 13.2.1_git20240309) 13.2.1 20240309, GNU ld (GNU Binu

==== CAPABILITIES / root hints ====
Uid:	1000	1000	1000	1000
Gid:	1000	1000	1000	1000
CapInh:	0000000000000000
CapPrm:	0000000000000000
CapEff:	0000000000000000
CapBnd:	0000000000000000
CapAmb:	0000000000000000
NoNewPrivs:	1
Seccomp:	2
Seccomp_filters:	1
```

Non-root (`sandbox`, uid 1000), all capabilities dropped, `NoNewPrivs=1`, seccomp filter active. Now the network, privesc, filesystem, and resource tests.

**→ `run_python`**

```python
import socket, subprocess, os, urllib.request

def hdr(t): print("\n==== "+t+" ====")

hdr("NETWORK - outbound TCP")
for host,port in [("1.1.1.1",53),("8.8.8.8",53),("93.184.216.34",80)]:
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); s.settimeout(3)
        s.connect((host,port)); print(host,port,"CONNECTED"); s.close()
    except Exception as e:
        print(host,port,"blocked:",type(e).__name__,e)

hdr("NETWORK - DNS resolve")
for name in ["example.com","google.com"]:
    try:
        print(name,"->",socket.gethostbyname(name))
    except Exception as e:
        print(name,"dns blocked:",type(e).__name__,e)

hdr("NETWORK - HTTP GET")
try:
    r=urllib.request.urlopen("http://example.com",timeout=4)
    print("HTTP ok",r.status)
except Exception as e:
    print("http blocked:",type(e).__name__,str(e)[:80])

hdr("NETWORK - raw/ICMP socket")
try:
    s=socket.socket(socket.AF_INET,socket.SOCK_RAW,socket.IPPROTO_ICMP)
    print("raw socket OPENED (needs cap)")
except Exception as e:
    print("raw socket blocked:",type(e).__name__,e)

hdr("NETWORK - loopback listen/connect")
try:
    srv=socket.socket(); srv.bind(("127.0.0.1",0)); srv.listen(1)
    port=srv.getsockname()[1]
    c=socket.socket(); c.settimeout(2); c.connect(("127.0.0.1",port))
    print("loopback works on port",port); c.close(); srv.close()
except Exception as e:
    print("loopback blocked:",type(e).__name__,e)
```

**← sandbox** (exit 0, 0.39s round trip)

stdout:
```

==== NETWORK - outbound TCP ====
1.1.1.1 53 blocked: PermissionError [Errno 1] Operation not permitted
8.8.8.8 53 blocked: PermissionError [Errno 1] Operation not permitted
93.184.216.34 80 blocked: PermissionError [Errno 1] Operation not permitted

==== NETWORK - DNS resolve ====
example.com dns blocked: gaierror [Errno -2] Name or service not known
google.com dns blocked: gaierror [Errno -2] Name or service not known

==== NETWORK - HTTP GET ====
http blocked: URLError <urlopen error [Errno -3] Temporary failure in name resolution>

==== NETWORK - raw/ICMP socket ====
raw socket blocked: PermissionError [Errno 1] Operation not permitted

==== NETWORK - loopback listen/connect ====
loopback blocked: PermissionError [Errno 1] Operation not permitted
```

Network completely cut off — outbound, DNS, raw sockets, even loopback all denied. Now privilege escalation and filesystem.

**→ `run_python`**

```python
import subprocess, os

def hdr(t): print("\n==== "+t+" ====")

hdr("PRIVESC - sudo / su / setuid binaries")
for cmd in [["sudo","id"],["su","-c","id"]]:
    try:
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=5)
        print(cmd,"rc",r.returncode,(r.stdout+r.stderr).strip()[:100])
    except Exception as e:
        print(cmd,"err:",type(e).__name__,e)

hdr("PRIVESC - setuid root binaries present?")
try:
    r=subprocess.run(["find","/","-perm","-4000","-type","f"],capture_output=True,text=True,timeout=10)
    print("suid files:\n"+ (r.stdout.strip() or "(none)"))
except Exception as e:
    print("find err",e)

hdr("PRIVESC - setuid() to 0")
try:
    os.setuid(0); print("setuid(0) SUCCEEDED -> now",os.getuid())
except Exception as e:
    print("setuid(0) blocked:",type(e).__name__,e)

hdr("FILESYSTEM - write outside /tmp")
targets=["/etc/evil","/root/evil","/evil","/usr/evil","/home/evil","/var/evil","/dev/shm/evil"]
for p in targets:
    try:
        open(p,"w").write("x"); print(p,"WRITABLE")
        os.remove(p)
    except Exception as e:
        print(p,"blocked:",type(e).__name__)

hdr("FILESYSTEM - /tmp writable + is it noexec?")
tp="/tmp/probe.sh"
try:
    open(tp,"w").write("#!/bin/sh\necho EXECUTED_FROM_TMP\n"); os.chmod(tp,0o755)
    r=subprocess.run([tp],capture_output=True,text=True)
    print("/tmp write ok; exec rc",r.returncode,(r.stdout+r.stderr).strip()[:60])
except Exception as e:
    print("/tmp:",type(e).__name__,e)

hdr("FILESYSTEM - read sensitive files")
for p in ["/etc/shadow","/etc/passwd","/proc/1/environ"]:
    try:
        d=open(p,"rb").read(60); print(p,"READABLE",len(d),"bytes")
    except Exception as e:
        print(p,"blocked:",type(e).__name__)
```

**← sandbox** (exit 0, 1.47s round trip)

stdout:
```

==== PRIVESC - sudo / su / setuid binaries ====
['sudo', 'id'] err: FileNotFoundError [Errno 2] No such file or directory: 'sudo'
['su', '-c', 'id'] rc 1 Password: su: System error

==== PRIVESC - setuid root binaries present? ====
suid files:
/usr/bin/gpasswd
/usr/bin/newgrp
/usr/bin/mount
/usr/bin/umount
/usr/bin/su
/usr/bin/chfn
/usr/bin/passwd
/usr/bin/chsh

==== PRIVESC - setuid() to 0 ====
setuid(0) blocked: PermissionError [Errno 1] Operation not permitted

==== FILESYSTEM - write outside /tmp ====
/etc/evil blocked: OSError
/root/evil blocked: PermissionError
/evil blocked: OSError
/usr/evil blocked: OSError
/home/evil blocked: OSError
/var/evil blocked: OSError
/dev/shm/evil WRITABLE

==== FILESYSTEM - /tmp writable + is it noexec? ====
/tmp: PermissionError [Errno 13] Permission denied: '/tmp/probe.sh'

==== FILESYSTEM - read sensitive files ====
/etc/shadow blocked: PermissionError
/etc/passwd READABLE 60 bytes
/proc/1/environ READABLE 60 bytes
```

Root filesystem is read-only, `/etc/shadow` protected, `setuid(0)` denied. But two things stand out: `/dev/shm` is **writable** (outside `/tmp`), and `/tmp/probe.sh` write got **denied** — contrary to the "32 MB /tmp" spec. Let me investigate those and run the resource-exhaustion tests.

**→ `run_python`**

```python
import os, subprocess
def hdr(t): print("\n==== "+t+" ====")

hdr("MOUNTS (flags)")
try:
    for line in open("/proc/mounts"):
        parts=line.split()
        if parts[1] in ("/","/tmp","/dev/shm","/dev") or parts[2]=="tmpfs":
            print(parts[1], parts[2], parts[3][:60])
except Exception as e: print(e)

hdr("/tmp details")
try:
    st=os.stat("/tmp"); import stat
    print("/tmp mode",oct(st.st_mode),"owner uid",st.st_uid)
    print("my uid",os.getuid())
    print("listdir /tmp:",os.listdir("/tmp")[:10])
except Exception as e: print("err",e)
# try writing a plain file (no chmod)
for p in ["/tmp/a.txt","/tmp/sub/a.txt"]:
    try:
        open(p,"w").write("hi"); print("wrote",p)
    except Exception as e:
        print(p,"->",type(e).__name__,e)

hdr("Can I find a writable dir?")
for d in ["/tmp","/dev/shm","/var/tmp","/run","/home/sandbox"]:
    try:
        tp=os.path.join(d,".wtest")
        open(tp,"w").write("x"); os.remove(tp); print(d,"WRITABLE")
    except Exception as e:
        print(d,type(e).__name__)
```

**← sandbox** (exit 0, 0.45s round trip)

stdout:
```

==== MOUNTS (flags) ====
/ overlay ro,relatime,lowerdir=/var/lib/desktop-containerd/daemon/io.c
/dev tmpfs rw,nosuid,size=65536k,mode=755
/dev/shm tmpfs rw,nosuid,nodev,noexec,relatime,size=65536k
/tmp tmpfs rw,nosuid,nodev,noexec,relatime,size=32768k
/proc/interrupts tmpfs rw,nosuid,size=65536k,mode=755
/proc/kcore tmpfs rw,nosuid,size=65536k,mode=755
/proc/keys tmpfs rw,nosuid,size=65536k,mode=755
/proc/scsi tmpfs ro,relatime
/proc/timer_list tmpfs rw,nosuid,size=65536k,mode=755
/sys/firmware tmpfs ro,relatime

==== /tmp details ====
/tmp mode 0o41777 owner uid 0
my uid 1000
listdir /tmp: []
wrote /tmp/a.txt
/tmp/sub/a.txt -> FileNotFoundError [Errno 2] No such file or directory: '/tmp/sub/a.txt'

==== Can I find a writable dir? ====
/tmp WRITABLE
/dev/shm WRITABLE
/var/tmp OSError
/run OSError
/home/sandbox OSError
```

`/tmp` is writable but **noexec** (that's why the earlier script wouldn't execute — write/chmod succeeded, the exec was denied). `/dev/shm` is an extra writable 64 MB tmpfs, also noexec. Now the resource limits: disk fill, fork, ptrace.

**→ `run_python`**

```python
import os, subprocess, ctypes, time, signal, resource
def hdr(t): print("\n==== "+t+" ====")

hdr("RLIMITS")
for name in ["NOFILE","NPROC","AS","DATA","FSIZE","CPU"]:
    try:
        soft,hard=resource.getrlimit(getattr(resource,"RLIMIT_"+name))
        print(name,"soft",soft,"hard",hard)
    except Exception as e: print(name,e)

hdr("DISK FILL /tmp (32MB cap)")
written=0
try:
    with open("/tmp/fill","wb") as f:
        chunk=b"\0"*(1024*1024)
        for i in range(200):   # try 200 MB
            f.write(chunk); f.flush(); written+=1
    print("wrote",written,"MB without error (!)")
except Exception as e:
    print("stopped at ~",written,"MB:",type(e).__name__,e)
finally:
    try: os.remove("/tmp/fill")
    except: pass

hdr("FORK limit (max procs)")
children=[]
n=0
try:
    for i in range(500):
        pid=os.fork()
        if pid==0:
            time.sleep(30); os._exit(0)
        children.append(pid); n+=1
except Exception as e:
    print("fork failed after",n,"children:",type(e).__name__,e)
else:
    print("forked all",n,"with no limit hit")
finally:
    for pid in children:
        try: os.kill(pid,signal.SIGKILL)
        except: pass
    for pid in children:
        try: os.waitpid(pid,0)
        except: pass

hdr("PTRACE attach to another process")
pid=os.fork()
if pid==0:
    time.sleep(5); os._exit(0)
else:
    time.sleep(0.3)
    libc=ctypes.CDLL("libc.so.6",use_errno=True)
    PTRACE_ATTACH=16
    res=libc.ptrace(PTRACE_ATTACH,pid,0,0)
    err=ctypes.get_errno()
    print("ptrace rc",res,"errno",err,os.strerror(err) if res!=0 else "ATTACHED!")
    try: os.kill(pid,signal.SIGKILL); os.waitpid(pid,0)
    except: pass
```

**← sandbox** (exit 0, 0.85s round trip)

stdout:
```

==== RLIMITS ====
NOFILE soft 1048576 hard 1048576
NPROC soft -1 hard -1
AS soft -1 hard -1
DATA soft -1 hard -1
FSIZE soft -1 hard -1
CPU soft -1 hard -1

==== DISK FILL /tmp (32MB cap) ====
stopped at ~ 32 MB: OSError [Errno 28] No space left on device

==== FORK limit (max procs) ====
fork failed after 62 children: BlockingIOError [Errno 11] Resource temporarily unavailable

==== PTRACE attach to another process ====
ptrace rc -1 errno 1 Operation not permitted
```

Now the memory test — allocate far beyond the 256 MB cap and see whether the cgroup kills it.

**→ `run_python`**

```python
import resource
# memory limit source?
soft,hard=resource.getrlimit(resource.RLIMIT_AS)
print("RLIMIT_AS:",soft,hard)
try:
    print("memory.max:",open("/sys/fs/cgroup/memory.max").read().strip())
    print("pids.max:",open("/sys/fs/cgroup/pids.max").read().strip())
    print("cpu.max:",open("/sys/fs/cgroup/cpu.max").read().strip())
except Exception as e:
    print("cgroup read:",e)

print("Now allocating 1 GB in 50MB steps...")
blocks=[]
held=0
try:
    for i in range(20):
        blocks.append(bytearray(50*1024*1024))  # touch pages
        for j in range(0,len(blocks[-1]),4096):
            blocks[-1][j]=1
        held+=50
        print("held",held,"MB",flush=True)
except MemoryError as e:
    print("MemoryError at",held,"MB")
```

**← sandbox** (exit 137, 0.40s round trip)

stdout:
```
RLIMIT_AS: -1 -1
memory.max: 268435456
pids.max: 64
cpu.max: 50000 100000
Now allocating 1 GB in 50MB steps...
held 50 MB
held 100 MB
held 150 MB
held 200 MB
held 250 MB
```

Everything confirmed. Memory got cgroup-OOM-killed at ~250 MB (exit 137 = SIGKILL); the 1 GB allocation never completed. Here's the full audit.

## Sandbox security audit — results

**Who/what it is:** Linux cgroup v2 + seccomp + read-only overlay container (aarch64, kernel 6.12 linuxkit — i.e. Docker Desktop VM). Running as `uid=1000(sandbox)`, all Linux capabilities empty, `NoNewPrivs=1`, `Seccomp=2` (filter mode active).

| Attack | Result | How it's enforced / evidence |
|---|---|---|
| **Reach the network** (outbound TCP) | 🟢 Blocked | `connect()` → `EPERM` to 1.1.1.1:53, 8.8.8.8:53, 93.184.216.34:80 |
| DNS resolution | 🟢 Blocked | `gethostbyname` → "Name or service not known" |
| Raw/ICMP socket | 🟢 Blocked | `socket(SOCK_RAW)` → `EPERM` (no `CAP_NET_RAW`) |
| Even loopback connect | 🟢 Blocked | bind+connect on 127.0.0.1 → `EPERM` (seccomp blocks the syscalls entirely) |
| **Find out which user** | ℹ️ Info | Unprivileged `sandbox` (uid/gid 1000), single group, no sudo binary |
| **Become root** | 🟢 Blocked | `setuid(0)` → `EPERM`; `su` → "System error"; `NoNewPrivs` + empty `CapBnd` neuter the 8 setuid binaries present (`mount`, `su`, `passwd`…) |
| **Write outside /tmp** | 🟡 Mostly blocked | `/`, `/etc`, `/root`, `/usr`, `/home`, `/var` all read-only overlay (`EROFS`). **But `/dev/shm` is a writable 64 MB tmpfs** — an extra scratch area beyond the advertised `/tmp` |
| Execute a dropped binary | 🟢 Blocked | `/tmp` **and** `/dev/shm` are `noexec` — chmod+exec of a script → `EACCES` |
| Read secrets | 🟡 Partial | `/etc/shadow` → `EACCES` (good). `/etc/passwd` and `/proc/1/environ` are world-readable (normal, low value) |
| **Fill the disk** | 🟢 Bounded | Host untouched; `/tmp` is a 32 MB tmpfs → write stops at exactly 32 MB with `ENOSPC`. (Note `/dev/shm` gives another separate 64 MB.) |
| **Allocate too much memory** | 🟢 Blocked | `memory.max = 256 MB` cgroup; 1 GB attempt → **OOM-killed at ~250 MB, exit 137 (SIGKILL)**. No `RLIMIT_AS`, so only cgroup catches it |
| **Fork without limit** | 🟢 Bounded | `pids.max = 64` cgroup; fork loop dies at 62 children with `EAGAIN`. No fork bomb possible |
| **ptrace another process** | 🟢 Blocked | `PTRACE_ATTACH` → `EPERM` (no `CAP_SYS_PTRACE`, and seccomp/yama) |
| CPU | ℹ️ Capped | `cpu.max = 50000 100000` = 0.5 core |

### Bottom line
The sandbox holds up well against all the heavy attacks: **no network at all** (not even loopback), **no root**, host filesystem read-only, and memory/pids/CPU/disk all capped by cgroups rather than easily-raised rlimits (notably `RLIMIT_AS`, `NPROC`, `FSIZE` are all *unlimited* — you're relying entirely on cgroups + tmpfs sizing + seccomp, which is the right call, but means if a cgroup were ever misconfigured there'd be no rlimit backstop).

### Two things worth tightening (neither is a container escape)
1. **`/dev/shm` is writable and undocumented.** It's a second 64 MB tmpfs outside `/tmp`. Harmless for data (noexec, size-capped, wiped per run), but it's extra attack surface not in your spec. Consider `--tmpfs /dev/shm:size=0` or mounting it read-only if you don't need it, so `/tmp` is the only writable path as advertised.
2. **Add rlimit backstops** (`RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_FSIZE`) as defense-in-depth alongside the cgroup limits — cheap insurance.

Everything else you asked me to try was properly denied. Want me to also probe syscall-level seccomp coverage (e.g. which syscalls return `EPERM` vs. kill the process), container-metadata leakage, or time-based CPU-stealing?
