# Agent Sandbox Runner — Roadmap to 8/10

## Where the project stands

Phases 1, 2, and 4 are built: a FastAPI service that runs untrusted code in a
disposable Docker container with resource caps, no network, a read-only root
filesystem, a non-root user, and an adversarial test suite proving each
containment mechanism works.

That is a **5–6/10 project**. The reason is blunt: everything in `runner.py` is
Docker flags. A reviewer who knows containers sees `--memory`, `--network=none`,
`--pids-limit` and correctly concludes that `docker run` gets 80% of this in one
line. It works, it's clean, it doesn't demonstrate anything hard.

Three pieces of work close that gap. Total: roughly two evenings plus one hour
of writing.

---

## The remaining path

```
[DONE] Phase 1  Minimum runner
[DONE] Phase 2  Isolation flags
[DONE] Phase 4  Adversarial test suite
   ↓
Phase 3  seccomp profile      ~1 evening    ← biggest single lever
   ↓
Phase 7  Benchmarks           ~half a day
   ↓
README   Writeup              ~1 hour       ← treat as a real phase
```

**Explicitly skipped:** Phase 5 (streaming), Phase 6 (stateful sessions),
gVisor, Firecracker. Reasoning at the bottom.

---

## Phase 3 — seccomp profile

**Why this one matters most.** A hand-written syscall filter is the thing that
cannot be mistaken for a wrapper around `docker run`. It is the difference
between configuring a sandbox and understanding one.

### Steps

1. **Get the baseline.** Download Docker's default seccomp profile
   (`profiles/seccomp/default.json` in the moby repo) into `profiles/sandbox.json`.
   Subtract from it — do not build an allowlist from scratch, that way lies a
   weekend of debugging why Python won't start.

2. **Remove these syscalls** (the ones a sandboxed script has no business calling):

   | Syscall | Why it's dangerous |
   |---|---|
   | `ptrace` | attach to and manipulate other processes |
   | `mount`, `umount2` | remount the filesystem, defeat read-only root |
   | `unshare`, `setns` | namespace manipulation, escape primitive |
   | `pivot_root` | change the root filesystem |
   | `bpf` | load kernel programs |
   | `perf_event_open` | historically a rich source of kernel exploits |
   | `keyctl` | kernel keyring access |
   | `init_module`, `finit_module`, `delete_module` | load kernel modules |
   | `kexec_load` | load a new kernel |

3. **Wire it in.** In `runner.py`, add to the `containers.create()` call:

   ```python
   security_opt=["no-new-privileges", "seccomp=/abs/path/to/profiles/sandbox.json"],
   ```

   Note: the path must be absolute. Read the file and pass its contents if
   relative paths give you trouble.

4. **Do the strace work.** This is the step that turns a copy-paste into an
   engineering story:

   ```bash
   strace -f -c python3 -c "print(1)"
   ```

   That prints the syscalls Python actually needs. Diff that set against what
   your profile permits. You will find syscalls you'd *like* to block but can't
   because the runtime needs them.

5. **Add two tests** to `tests/test_adversarial.py`:
   - `ptrace` attach returns `EPERM`
   - `test_normal_code_still_works` still passes (proves you didn't over-restrict)

### Done when

The profile is applied, the ptrace test passes, normal code still runs, and the
README has a paragraph naming the syscalls you couldn't remove and why. **That
paragraph is worth more than the JSON file.**

---

## Phase 7 — Benchmarks

**Why.** A README with a measured number beats three undocumented repos. You
need at least one.

### Minimum version (~2 hours)

Write `bench/cold_start.py`: run 100 executions of `print(1)`, record end-to-end
latency, report p50 and p95. Then break the time down by stage — `create`,
`start`, `wait`, `logs`, `remove` — so you can say *where* the time goes, not
just how much there is.

Also measure seccomp overhead: same benchmark with and without the profile. It
should be nearly zero, and showing that is a genuine finding, not a null result.

### Stretch (~1 more evening, worth it if you have it)

Add a **warm container pool**: keep N containers pre-started, blocked reading on
a pipe, hand one out per request and recycle it. Report cold vs. warm p50.
This typically goes from ~250ms to ~15ms, which is a headline bullet:

> *Cut p50 execution latency from 254ms to 16ms via a pre-warmed container pool.*

### Done when

`bench/results/` has numbers and the README quotes one of them in the first
paragraph.

---

## README — treat this as a phase, not an afterthought

Budget a full hour. Structure:

1. **One-sentence description** of what the service does.
2. **The measured result**, up top. Not buried.
3. **The containment table** — attack, mechanism, outcome. This is the thing
   reviewers actually stop and read.
4. **Setup and usage**, copy-pasteable, verified working from a clean clone.
5. **Known limitations**, honest and specific.

On that last section: it feels counterintuitive to list what you didn't do, but
"no user-namespace remapping, so container uid 1000 is host uid 1000" reads as
someone who understands the threat model. Quietly omitting it reads as someone
who didn't think about it. It costs nothing and buys real credit.

---

## What's deliberately skipped, and why

| Skipped | Reason |
|---|---|
| **Phase 5 — streaming (SSE/WebSockets)** | Fiddly (demuxing Docker's multiplexed stream, backpressure, byte caps) for a feature reviewers assume you could add. Poor return per hour. |
| **Phase 6 — stateful sessions** | Genuinely the most interesting engineering on the list — session lifecycle, TTL, idle reaping, concurrency caps, possibly the Jupyter kernel protocol. It is a project unto itself. Revisit only if this one gets traction. |
| **gVisor / Firecracker** | Installing `runsc` is exactly the kind of yak-shave that eats a weekend and teaches you little. Firecracker is a separate project's worth of work. |

---

## Calibration

The 8/10 is not purely a function of features. A repo with a clean containment
table, one measured p95, and honest limitations will out-score a repo with
stateful sessions and no writeup.

If you run out of time mid-way, the priority order is:

1. seccomp profile + the strace paragraph
2. README writeup
3. Cold-start benchmark
4. Warm pool

Stop anywhere in that list and the project is still coherent.
