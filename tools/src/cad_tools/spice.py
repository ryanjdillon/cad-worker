"""Simulate a SPICE netlist with ngspice in batch mode.

The netlist comes from the caller, and ngspice's control language can run
programs and read files. `check_netlist` refuses a netlist before ngspice
sees it. The rules come from the ngspice-45 source (src/frontend):

- Control commands: only the names in CONTROL_COMMANDS. Each other command
  can be a way out: `shell` calls system() (com_shell.c), `edit` runs an
  editor through system() (inp.c, doedit), `bug` runs the mail program
  (misccoms.c), `hardcopy` and `gnuplot` can call system()
  (com_hardcopy.c, plotting/gnuplot.c), `aspice` and `rspice` start other
  processes (aspice.c; `rspice` through `rsh`), `codemodel`, `osdi` and
  `use` load shared libraries, and `source`, `load`, `fopen`,
  `fread`, `snload` and `mc_source` read files. `alias` could give a
  refused command an allowed name. An allowlist also refuses a command name
  that comes from a variable (`$cmd`).
- A backquote anywhere: ngspice runs the text between two backquotes as a
  shell command (parser/backq.c, popen).
- `pre_<command>` in a control block runs <command> before the circuit is
  parsed (inp.c); the part after `pre_` must be allowed too.
- A first line that starts with `*ng_script`: then the whole file is control
  commands (inp.c).
- `.include`, `.inc` and `.lib` cards read files (inpcom.c). The tool takes
  the whole circuit inline, so a model goes into the netlist.
- A parameter that ends in `file` (`file=`, `input_file=`, `state_file=`):
  XSPICE models such as filesource read their data from that file.

`;` separates commands on one control line (parser/lexical.c), and a line
that starts with `+` continues the line before it.
"""

import os
import re
from pathlib import Path

from cad_tools.process import Run, run

NGSPICE = os.environ.get("CAD_TOOLS_NGSPICE", "ngspice")
MAX_NETLIST_BYTES = 1_000_000

# ngspice-45 src/frontend/commands.c lists every command. These run
# analyses, compute and print values, and control the flow of a script.
CONTROL_COMMANDS = frozenset(
    """
    ac alter altermod alterparam asciiplot break compose continue cross
    cutout dc define deftype delete destroy devhelp disto display dowhile
    echo else end fft foreach fourier goto if inventory label let linearize
    listing meas noise op option options print psd pss pz quit remcirc
    remzerovec repeat reset reshape resume run save sens set setcirc setplot
    setscale setseed settype shift show showmod sp spec state status step
    stop strcmp strslice strstr tf trace tran transpose undefine unlet unset
    version where while
    """.split()
)
FILE_CARDS = (".include", ".inc", ".lib")
FILE_PARAMETER = re.compile(r"\b\w*file\s*=", re.IGNORECASE)
VALUE_LINE = re.compile(
    r"^\s*([A-Za-z_][\w.\[\]()]*)\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*$",
    re.MULTILINE,
)


def logical_lines(netlist: str) -> list[str]:
    """The netlist's lines, with each `+` continuation joined to its line."""
    lines: list[str] = []
    for raw in netlist.splitlines():
        stripped = raw.strip()
        if stripped.startswith("+") and lines:
            lines[-1] += " " + stripped[1:].strip()
        else:
            lines.append(stripped)
    return lines


def check_netlist(netlist: str) -> None:
    """Raise ValueError with every reason when the netlist is refused."""
    data = netlist.encode("utf-8")
    if not data.strip():
        raise ValueError("netlist is empty")
    if len(data) > MAX_NETLIST_BYTES:
        raise ValueError(
            f"netlist has {len(data)} bytes; the limit is {MAX_NETLIST_BYTES}"
        )
    problems = []
    if "`" in netlist:
        problems.append("a backquote (ngspice runs `...` as a shell command)")
    lines = logical_lines(netlist)
    if lines and lines[0].lower().startswith("*ng_script"):
        problems.append("a first line *ng_script (the file would be a command script)")
    in_control = False
    for number, line in enumerate(lines, start=1):
        lower = line.lower()
        if lower.startswith(".control"):
            in_control = True
            continue
        if lower.startswith(".endc"):
            in_control = False
            continue
        if in_control:
            if not line or line.startswith(("*", "#")):
                continue
            for command in line.split(";"):
                words = command.split()
                if not words:
                    continue
                name = words[0].lower()
                if name.startswith("pre_"):
                    name = name[len("pre_") :]
                if name not in CONTROL_COMMANDS:
                    problems.append(f"line {number}: control command {words[0]!r}")
            continue
        if lower.startswith(FILE_CARDS):
            problems.append(f"line {number}: {line.split()[0]} (it reads a file)")
        elif not lower.startswith("*") and FILE_PARAMETER.search(line):
            problems.append(f"line {number}: a file parameter (it reads a file)")
    if problems:
        raise ValueError(
            "netlist refused: "
            + "; ".join(problems)
            + ". Allowed control commands: "
            + " ".join(sorted(CONTROL_COMMANDS))
        )


def values(stdout: str) -> dict[str, float]:
    """The `name = value` lines that `meas` and `print` write."""
    found = {}
    for name, value in VALUE_LINE.findall(stdout):
        try:
            found[name] = float(value)
        except ValueError:
            continue
    return found


def simulate(netlist: str, work: Path, timeout_s: int) -> Run:
    """Check and run the netlist in the directory work."""
    check_netlist(netlist)
    path = work / "circuit.cir"
    # ngspice reads the last line only when it ends with a newline.
    path.write_text(netlist if netlist.endswith("\n") else netlist + "\n")
    # -b: batch mode; -n: no .spiceinit from the user or the working
    # directory, so no file can change the result (`ngspice --help`).
    return run([NGSPICE, "-b", "-n", path.name], work, timeout_s)
