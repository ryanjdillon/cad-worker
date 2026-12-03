"""Simulate a SPICE netlist with ngspice in batch mode.

The netlist comes from the caller, and ngspice's control language can run
programs and read files. `check_netlist` refuses a netlist before ngspice
sees it. The rules come from the ngspice-45 source (src/frontend unless
named):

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
- A line that starts with `*#`, also with spaces before it: ngspice runs its
  text as a control command, also outside a .control block (inp.c,
  inp_spsource: "Special control lines outside of .control section").
- A backquote anywhere: ngspice runs the text between two backquotes as a
  shell command (parser/backq.c, popen).
- `pre_<command>` in a control block runs <command> before the circuit is
  parsed (inp.c); the part after `pre_` must be allowed too.
- A first line that starts with `*ng_script`: then the whole file is control
  commands (inp.c).
- `<` and `>` in a control line: ngspice reads them as file redirection
  (control.c, cp_redirect). Comparisons can use gt, lt, ge, le and ne
  (parse.c, the lexer).
- A `+` continuation line in a control block. The checker refuses it, so it
  does not need to join control lines the same way as ngspice.
- `.include`, `.inc` and `.lib` cards read files (inpcom.c). The tool takes
  the whole circuit inline, so a model goes into the netlist. ngspice-45 has
  no `.osdi` card (inpcom.c); the `osdi` command is not allowed.
- A parameter that ends in `file` (`file=`, `input_file=`, `state_file=`,
  `process_file=`), in a circuit line or a control line (for example
  `altermod ... file=`): XSPICE code models read data from that file
  (xspice/icm: filesource, xfer, d_source, d_state, table2D, table3D).
- The code models `d_cosim` and `d_process`, and a `simulation=` parameter:
  d_cosim loads a shared library with dlopen()
  (xspice/icm/digital/d_cosim/cfunc.mod), and d_process starts a program
  (xspice/icm/digital/d_process/cfunc.mod).

`;` separates commands on one control line (parser/lexical.c). Outside a
control block, a `+` line continues the last line that is not a comment.
"""

import os
import re
from pathlib import Path

from cad_tools.process import Run, run


def program() -> str:
    """The ngspice executable; CAD_TOOLS_NGSPICE names it (the image sets it)."""
    return os.environ.get("CAD_TOOLS_NGSPICE", "ngspice")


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
CODE_MODELS = re.compile(r"\b(d_cosim|d_process)\b|\bsimulation\s*=", re.IGNORECASE)
NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
# `name = value`, `name = re,im` (a complex value), and for meas the pairs
# that follow, such as `targ= ... trig= ...` or `at= ...`.
VALUE_LINE = re.compile(
    rf"^\s*([A-Za-z_][\w.\[\]()]*)\s*=\s*({NUMBER})(?:\s*,\s*({NUMBER}))?((?:\s+\w+=\s*{NUMBER})*)\s*$",
    re.MULTILINE,
)
EXTRA_PAIR = re.compile(rf"(\w+)=\s*({NUMBER})")
# The stdout that values() parses: enough for long meas and print output.
PARSE_BYTES = 16 * 1024 * 1024


def is_comment(line: str) -> bool:
    """A comment line: `*` but not `*#` (a stripped line)."""
    return line.startswith("*") and not line.startswith("*#")


def logical_lines(netlist: str) -> list[tuple[int, str]]:
    """(line number, text) of the stripped lines. A `+` line is joined to
    the last line that is not a comment or blank, and the joined line keeps
    the number of its first line. A `+` line keeps its own entry too, so a
    check can see it in a control block."""
    lines: list[list] = []
    anchor = None
    for number, raw in enumerate(netlist.splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("+") and anchor is not None:
            anchor[1] += " " + stripped[1:].strip()
        lines.append([number, stripped])
        if stripped and not is_comment(stripped) and not stripped.startswith("+"):
            anchor = lines[-1]
    return [(n, t) for n, t in lines]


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
    if lines and lines[0][1].lower().startswith("*ng_script"):
        problems.append("a first line *ng_script (the file would be a command script)")
    in_control = False
    for number, line in lines:
        lower = line.lower()
        if lower.startswith("*#"):
            problems.append(f"line {number}: *# (ngspice runs it as a command)")
            continue
        if not line or is_comment(line):
            continue
        if FILE_PARAMETER.search(line):
            problems.append(f"line {number}: a file parameter (it reads a file)")
        if CODE_MODELS.search(line):
            problems.append(
                f"line {number}: d_cosim, d_process or simulation= (it loads a"
                " library or starts a program)"
            )
        if lower.startswith(".control"):
            in_control = True
            continue
        if lower.startswith(".endc"):
            in_control = False
            continue
        if in_control:
            if line.startswith("#"):
                continue
            if line.startswith("+"):
                problems.append(f"line {number}: a + line in a control block")
                continue
            if "<" in line or ">" in line:
                problems.append(
                    f"line {number}: < or > (redirection); compare with gt, lt,"
                    " ge, le or ne"
                )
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
    if problems:
        raise ValueError(
            "netlist refused: "
            + "; ".join(dict.fromkeys(problems))
            + ". Allowed control commands: "
            + " ".join(sorted(CONTROL_COMMANDS))
        )


def values(stdout: str) -> dict[str, float | list[float]]:
    """The `name = value` lines that `meas` and `print` write.

    A complex value is [real, imaginary]. The pairs after a meas result
    (`targ=`, `trig=`, `at=`) become `name.targ` and so on.
    """
    found: dict = {}
    for name, real, imag, extra in VALUE_LINE.findall(stdout):
        found[name] = [float(real), float(imag)] if imag else float(real)
        for key, value in EXTRA_PAIR.findall(extra):
            found[f"{name}.{key}"] = float(value)
    return found


def simulate(netlist: str, work: Path, timeout_s: int) -> Run:
    """Check and run the netlist in the directory work."""
    check_netlist(netlist)
    path = work / "circuit.cir"
    # ngspice reads the last line only when it ends with a newline.
    path.write_text(netlist if netlist.endswith("\n") else netlist + "\n")
    # -b: batch mode; -n: no .spiceinit from the user or the working
    # directory, so no file can change the result (`ngspice --help`).
    return run(
        [program(), "-b", "-n", path.name], work, timeout_s, capture_bytes=PARSE_BYTES
    )
