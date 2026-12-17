"""
CI smoke test: can the interpreter start under the seccomp allowlist at all?

On failure it emits a GitHub annotation with the sandbox's stderr, and retries
under Docker's default profile so the annotation says whether the allowlist is
the cause.
"""

import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import runner  # noqa: E402


def annotate(title: str, text: str) -> None:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::error title={title}::{text}")


def attempt() -> str | None:
    """None on success, else a description of what went wrong."""
    try:
        r = runner.run_code("print(1)", timeout_s=20)
    except Exception:
        return traceback.format_exc()[-1500:]
    if r.stdout == "1\n" and r.exit_code == 0:
        return None
    return f"exit_code={r.exit_code} timed_out={r.timed_out}\nstdout={r.stdout!r}\nstderr:\n{r.stderr[-1500:]}"


error = attempt()
if error is None:
    print("sandbox profile: ok")
    sys.exit(0)

runner.SECCOMP_PROFILE = (Path(runner.__file__).parent / "seccomp/default.json").read_text()
fallback = attempt()
verdict = (
    "works under Docker's default profile, so the allowlist is missing a syscall"
    if fallback is None
    else "also fails under Docker's default profile, so the cause is not the allowlist"
)
annotate("print(1) failed in the sandbox", f"{verdict}\n\n{error}"
         + ("" if fallback is None else f"\n--- with default profile ---\n{fallback}"))
sys.exit(1)
