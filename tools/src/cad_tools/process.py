"""Run one CLI program for one tool call, with limits.

Each call gets its own scratch directory and its own process group. stdin is
/dev/null, and output goes to temporary files, so a program that prints
without end cannot fill the server's memory. A timeout kills the whole
process group, also the processes that the program started.
"""

import os
import signal
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

# The longest run that a caller can ask for.
MAX_TIMEOUT_S = 600
# The end of stdout and stderr that a result keeps.
OUTPUT_TAIL = 8000

# The CAD programs are CPU-bound. More runs at the same time make each run
# slower and can exhaust the pod's memory, so the server runs a fixed number
# and the others wait.
_jobs = threading.BoundedSemaphore(int(os.environ.get("CAD_TOOLS_MAX_JOBS", "2")))


@dataclass
class Run:
    """The result of one program run."""

    exit_code: int | None
    timed_out: bool
    stdout: str
    stderr: str


def clamp_timeout(timeout_s: int | float, default: int) -> int:
    """A timeout in whole seconds, from 1 to MAX_TIMEOUT_S."""
    if timeout_s is None:
        return default
    return max(1, min(int(timeout_s), MAX_TIMEOUT_S))


def tail(stream, size: int = OUTPUT_TAIL) -> str:
    """The last `size` bytes of a temporary file, decoded leniently."""
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - size))
    return stream.read().decode("utf-8", "replace")


@contextmanager
def scratch_dir():
    """A new temporary directory for one call; removed after the call."""
    with tempfile.TemporaryDirectory(prefix="cad-tools-") as path:
        yield Path(path)


def run(cmd: list[str], cwd: Path, timeout_s: int, env: dict | None = None) -> Run:
    """Run cmd in cwd and wait at most timeout_s seconds."""
    # HOME in the scratch directory: the programs write settings and caches
    # there, and nothing must stay for the next call.
    run_env = {**os.environ, "HOME": str(cwd / "home"), **(env or {})}
    (cwd / "home").mkdir(exist_ok=True)
    with _jobs, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            [str(c) for c in cmd],
            cwd=cwd,
            env=run_env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            exit_code, timed_out = proc.wait(timeout=timeout_s), False
        except subprocess.TimeoutExpired:
            exit_code, timed_out = None, True
        # Also stops what the program left running after it exited.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        return Run(exit_code, timed_out, tail(out), tail(err))
