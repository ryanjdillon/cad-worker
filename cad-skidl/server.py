"""cad-skidl: run a SKiDL script under the CAD workspace, over MCP (stdio).

A schematic's source of truth is SKiDL Python, and the KiCad MCP server has no
tool that runs it. This server runs one script per call with the image's Python
(SKiDL, kinet2pcb and pcbnew). It runs the script as `python <path>` from the
product's root, /srv/cad/<product>, with that root on PYTHONPATH, the same way
a product repo's own checks run it. The script decides what
to write: `ERC()`, `generate_netlist()`, or `generate_pcb()` for a new board.

The script is agent-written code. It runs as the pod's user, with the pod's
limits and no network, the same as the KiCad server's own tools.
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

CAD_ROOT = Path(os.environ.get("CAD_ROOT", "/srv/cad")).resolve()
MAX_TIMEOUT_S = 600
OUTPUT_TAIL = 8000
# Directories that hold no design output; skip them when listing changed files.
SKIP_DIRS = {".git", "__pycache__", ".venv"}

app = MCPServer(
    "cad-skidl",
    instructions=(
        "Runs a SKiDL script under /srv/cad/<product>. The script writes its own "
        "outputs: ERC(), generate_netlist(), or generate_pcb() for a new board. "
        "generate_pcb() writes a new .kicad_pcb with the parts unplaced; it does "
        "not update a board that is already placed. Give generate_pcb() "
        "fp_libs=[os.environ['KICAD10_FOOTPRINT_DIR']]: without it, kinet2pcb "
        "1.1.4 finds no footprint library and stops with a KeyError."
    ),
)


def resolve_script(script: str) -> Path:
    """The script's real path, refused unless it is a .py file under CAD_ROOT."""
    path = Path(script)
    if not path.is_absolute():
        path = CAD_ROOT / path
    path = path.resolve()
    if not path.is_relative_to(CAD_ROOT):
        raise ValueError(f"{script} is not under {CAD_ROOT}")
    if path.suffix != ".py" or not path.is_file():
        raise ValueError(f"{script} is not a Python file")
    return path


def product_root(path: Path) -> Path:
    """/srv/cad/<product> for a path below it."""
    parts = path.relative_to(CAD_ROOT).parts
    if len(parts) < 2:
        raise ValueError(f"{path} is not inside a product directory")
    return CAD_ROOT / parts[0]


def tail(stream) -> str:
    """The last OUTPUT_TAIL bytes of a temporary file, decoded leniently."""
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - OUTPUT_TAIL))
    return stream.read().decode("utf-8", "replace")


def changed_files(root: Path, since: float) -> list[str]:
    """Files under root modified at or after since, relative to root.

    Best effort: it also lists files that another writer (the desktop, another
    run) changed in the same window, and it misses files written with an older
    mtime or deleted.
    """
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = Path(dirpath, name)
            try:
                if path.lstat().st_mtime >= since:
                    found.append(str(path.relative_to(root)))
            except OSError:
                continue
    return sorted(found)


@app.tool()
def run_skidl(script: str, timeout_s: int = 120) -> dict:
    """Run a SKiDL script and report its result.

    Args:
        script: path to the .py file, absolute or relative to /srv/cad, in a
            product directory (/srv/cad/<product>/...).
        timeout_s: seconds before the run is stopped (at most 600).

    Returns the exit code, the end of stdout and stderr, and the files in the
    product directory that the run wrote, relative to it. A nonzero exit code means the
    script failed; read stderr. Check ERC results in the output or the .erc file.
    """
    path = resolve_script(script)
    root = product_root(path)
    timeout = max(1, min(int(timeout_s), MAX_TIMEOUT_S))
    # Whole seconds: some file systems store mtime in whole seconds.
    start = int(time.time())
    # stdin is /dev/null: this server's own stdin is the MCP transport. Output
    # goes to files in /tmp, so a script that prints without end cannot fill
    # this server's memory. The script gets its own process group, so a
    # timeout also stops the processes it started.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            [sys.executable, str(path)],
            cwd=root,
            env={**os.environ, "PYTHONPATH": str(root)},
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            exit_code, timed_out = proc.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            exit_code, timed_out = None, True
        # Also stops what the script left running after it exited.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        stdout, stderr = tail(out), tail(err)
    return {
        "script": str(path.relative_to(root)),
        "product": root.name,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "stdout": stdout[-OUTPUT_TAIL:],
        "stderr": stderr[-OUTPUT_TAIL:],
        "written": changed_files(root, start),
    }


if __name__ == "__main__":
    app.run()
