"""Run one CLI program for one tool call, with limits.

Each call gets its own scratch directory and its own process group. stdin is
/dev/null, and output goes to temporary files, so a program that prints
without end cannot fill the server's memory. A timeout kills the whole
process group, also the processes that the program started.

The program gets a minimal environment (MINIMAL_ENV, with HOME and TMPDIR in
the scratch directory), and resource limits through util-linux `prlimit`:
RLIMIT_FSIZE stops a program that writes a very large file, and RLIMIT_CPU
is a second stop after the timeout. There is no RLIMIT_AS: OrcaSlicer 2.4.2
failed to slice a 20 mm cube with 1 GiB and 2 GiB of address space, and
sliced it with 4 GiB (tested 2026-12-03). The pod's memory limit is the
memory control.
"""

import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

# The longest run that a caller can ask for.
MAX_TIMEOUT_S = 600
# The end of stdout and stderr that a result keeps.
OUTPUT_TAIL = 8000
# The largest file that a program can write (RLIMIT_FSIZE).
MAX_FILE_BYTES = 256 * 1024 * 1024
# The environment variables that a program gets from the server.
MINIMAL_ENV = ("PATH", "FONTCONFIG_FILE", "__EGL_VENDOR_LIBRARY_FILENAMES")

# The CAD programs are CPU-bound. More runs at the same time make each run
# slower and can exhaust the pod's memory, so the server runs a fixed number.
# A call waits at most QUEUE_WAIT_S for a free slot, then gets Busy.
_jobs = threading.BoundedSemaphore(int(os.environ.get("CAD_TOOLS_MAX_JOBS", "2")))
QUEUE_WAIT_S = float(os.environ.get("CAD_TOOLS_QUEUE_WAIT_S", "120"))


class Busy(Exception):
    """All job slots stayed in use for QUEUE_WAIT_S."""


@dataclass
class Run:
    """The result of one program run."""

    exit_code: int | None
    timed_out: bool
    stdout: str
    stderr: str
    # The last `capture_bytes` of stdout, for a caller that parses it.
    stdout_full: str = ""


class Deadline:
    """The time left for a call that runs more than one program."""

    def __init__(self, seconds: int):
        self.end = time.monotonic() + seconds

    def left(self) -> int:
        """Whole seconds left, at least 1."""
        return max(1, int(self.end - time.monotonic()))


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


def read_capped(path: Path, limit: int) -> bytes | None:
    """The file's bytes, or None when it is missing or larger than limit.

    The size is checked before the read, so a large file never comes into
    memory.
    """
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def read_ends(path: Path, head: int, end: int) -> str:
    """The first `head` and the last `end` bytes of a file, decoded leniently."""
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        if size <= head + end:
            stream.seek(0)
            return stream.read().decode("utf-8", "replace")
        stream.seek(0)
        first = stream.read(head)
        stream.seek(size - end)
        return (first + b"\n" + stream.read()).decode("utf-8", "replace")


@contextmanager
def scratch_dir():
    """A new temporary directory for one call; removed after the call."""
    with tempfile.TemporaryDirectory(prefix="cad-tools-") as path:
        yield Path(path)


def limits(timeout_s: int) -> list[str]:
    """The prlimit prefix of a command; empty when prlimit is not there."""
    prlimit = os.environ.get("CAD_TOOLS_PRLIMIT") or shutil.which("prlimit")
    if not prlimit:
        return []
    # RLIMIT_CPU counts the CPU time of all threads, so a multi-threaded
    # slicer can use more CPU seconds than wall seconds.
    cpu = timeout_s * max(1, os.cpu_count() or 1) + 10
    return [prlimit, f"--fsize={MAX_FILE_BYTES}", f"--cpu={cpu}", "--"]


def run(
    cmd: list,
    cwd: Path,
    timeout_s: int,
    *,
    capture_bytes: int = 0,
    queue: bool = True,
    wait_s: float | None = None,
) -> Run:
    """Run cmd in cwd and wait at most timeout_s seconds.

    capture_bytes: also keep this many bytes of the end of stdout.
    queue: take a job slot; False only for short runs such as --version.
    wait_s: the longest wait for a job slot (default QUEUE_WAIT_S).
    """
    home, tmp = cwd / "home", cwd / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    # HOME and TMPDIR in the scratch directory: the programs write settings,
    # caches and temporary files there, and the call removes them.
    env = {k: os.environ[k] for k in MINIMAL_ENV if k in os.environ}
    env |= {"HOME": str(home), "TMPDIR": str(tmp)}
    wait = QUEUE_WAIT_S if wait_s is None else wait_s
    if queue and not _jobs.acquire(timeout=wait):
        raise Busy(
            f"the server is busy: no free job slot in {wait:.0f} s; try again later"
        )
    try:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                [*limits(timeout_s), *(str(c) for c in cmd)],
                cwd=cwd,
                env=env,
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
            full = tail(out, capture_bytes) if capture_bytes else ""
            return Run(exit_code, timed_out, tail(out), tail(err), full)
    finally:
        if queue:
            _jobs.release()
