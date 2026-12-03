# cad-tools

One MCP server with one tool for each CAD command-line program: OpenSCAD,
ngspice and OrcaSlicer, and a part lookup in a jlcparts database. One
gateway route is to serve both personal agents and Paperclip agents (owner
decision, 2026-12-02); the route is not in this repo. Linear:
DIL-1091 (ngspice), DIL-1092 (LCSC part lookup), DIL-1093 (OrcaSlicer) and
DIL-1094 (OpenSCAD), the gateway part of each.

The image is built with Nix, from the same nixpkgs commit as skrap's
`flake.lock`. Thus each program here is the same build as in skrap's dev
shell and CI, and on the laconchita desktop.

## Decisions

- One small server, one tool for each program. The owner decided this on
  2026-12-01 and 2026-12-02. The issues name upstream MCP servers
  (spicebridge for ngspice, RobertCoop/openscad-mcp for OpenSCAD). They are
  not used: one server with the same limits for each tool is less to audit
  and to keep in step with skrap.
- Nix builds the image, with nixpkgs pinned to the commit in skrap's
  `flake.lock`, so the versions are the versions that CI tests.
- Each input is inline in the call. The tools share no files, and nothing
  stays between calls. The server runs in stateless HTTP mode, so any
  replica can answer any request.
- The Debian KiCad image at the root of this repo does not change.

## Tools

| Tool | Inputs | Output |
| -- | -- | -- |
| `render_openscad` | `source`, `png` (default true), `stl` (default false), `imgsize` ("800,600"), `camera`, `timeout_s` (120) | PNG as image content; bounding box (mm), facet and vertex counts; binary STL in base64 on request |
| `simulate_spice` | `netlist`, `timeout_s` (60) | exit code; each `name = value` line of `meas` and `print` (a complex value as [real, imaginary], meas pairs such as `targ=` as `name.targ`); the end of stdout and stderr |
| `slice` | `stl_base64` or `openscad_source`; `vendor`, `printer`, `process`, `filament`, `bed_type`; `return_gcode` (false); `timeout_s` (300, for the whole call) | print time, filament (mm, cm3, g), layers, height, first-layer bed temperature, slicer warnings; G-code on request |
| `lookup_part` | `query` (at most 8 words) or `lcsc`; `category`, `package`, `basic_only`, `in_stock`, `limit` (10) | LCSC number, manufacturer part number, description, package, stock, basic or extended, `unit_price_usd` (the price break with the lowest quantity) and all price breaks; the database's age |
| `versions` | none | each program's own version line, the nixpkgs versions and commit, the database path |

An input fault (for example a bad `imgsize`) gives an error result with the
reason. So does a full job queue ("the server is busy"). The SDK hides the text of other exceptions from the client (mcp
2.3.0, `mcp/server/mcpserver/tools/base.py`, `Tool.run`), so the tools
return input faults as results.

### How each tool runs

`src/cad_tools/process.py` has this code.

- Each call gets a new directory in `/tmp`, removed after the call. `HOME`
  and `TMPDIR` are in that directory, so the programs write their settings,
  caches and temporary files there. ngspice cannot write elsewhere: the
  checker refuses redirection and the file writers (see below). Thus nothing
  stays between calls.
- A program gets only `PATH`, `FONTCONFIG_FILE`,
  `__EGL_VENDOR_LIBRARY_FILENAMES`, `HOME` and `TMPDIR` from the server's
  environment.
- util-linux `prlimit` sets RLIMIT_FSIZE to 256 MiB, so a program cannot
  write a larger file, and RLIMIT_CPU to the timeout times the CPU count,
  plus 10 s. There is no RLIMIT_AS: OrcaSlicer 2.4.2 did not slice a 20 mm
  cube with 1 GiB or 2 GiB of address space, and did with 4 GiB (tested
  2026-12-03). Use the pod's memory limit.
- stdin is `/dev/null`. Output goes to temporary files, and a result keeps
  the last 8000 bytes of each. `simulate_spice` parses up to the last
  16 MiB of stdout for its values.
- The server checks the size of each output file before it reads it. For
  the statistics it reads only the first 16 KiB and the last 256 KiB of the
  G-code.
- Each program runs in its own process group, and a timeout kills the
  group.
- At most `CAD_TOOLS_MAX_JOBS` programs (default 2) run at the same time. A
  call waits at most `CAD_TOOLS_QUEUE_WAIT_S` (default 120 s) for a free
  slot, then gets a "busy" error. `versions` takes no slot.
- The SDK runs each tool in a worker thread (mcp 2.3.0,
  `mcp/server/mcpserver/utilities/func_metadata.py`,
  `anyio.to_thread.run_sync`), so a long call does not stop other calls.
  `tests/test_server.py` runs two calls at the same time.

- OpenSCAD: `openscad [-o part.stl] -o part.png --imgsize=W,H
  (--camera=... | --viewall --autocenter) --render --summary all
  --summary-file summary.json part.scad`. One run writes every output; the
  format comes from the file extension. `--export-format binstl` would apply
  to the PNG too, so the server converts the ASCII STL to binary. The
  summary JSON gives the bounding box and the facet count. OpenSCAD uses
  Manifold, its default backend (`openscad --help`).
- ngspice: `ngspice -b -n circuit.cir`. `-b` is batch mode, and `-n` reads
  no `.spiceinit` (skrap `docs/cad-tools.md`, "ngspice").
- OrcaSlicer: `orca-slicer --datadir data --load-settings
  "machine.json;process.json" --load-filaments filament.json --arrange 1
  --ensure-on-bed --slice 0 --outputdir out part.stl`, the same command as
  skrap's `mech/orca.py`. The server merges each bundled profile with its
  `inherits` chain first, because the CLI does not read the parents. The
  statistics come from the G-code's header block and the comment and
  config blocks at its end. The first-layer bed temperature is the config
  block's key for the bed type (for example `hot_plate_temp_initial_layer`
  for "High Temp Plate"): the first M140 or M190 can come from the printer's
  start G-code. `slice` from OpenSCAD source runs OpenSCAD and then
  OrcaSlicer in the one `timeout_s`.
- jlcparts: SQLite, opened read-only and immutable for each call, with a
  20 s limit for each query.

The image has no `/bin/sh`. ngspice's `shell` command, backquotes and its
other `system()` calls need it (`com_shell.c` uses `$SHELL` or `/bin/sh`), so
this is a second layer under the netlist checks, not the main control. The
integration test checks that it is not there.

### Limits

| Input or output | Limit |
| -- | -- |
| OpenSCAD source, SPICE netlist | 1 MB each |
| PNG returned | 5 MB; `imgsize` sides 16 to 2048 px |
| STL returned by `render_openscad` | 5 MB (binary); a larger STL gives only its size |
| STL into `slice` | 10 MB |
| G-code returned | 5 MB |
| HTTP request body | 16 MiB |
| `timeout_s` | 1 to 600 s |
| A file that a program writes | 256 MiB (RLIMIT_FSIZE) |
| Wait for a job slot | 120 s (`CAD_TOOLS_QUEUE_WAIT_S`) |
| `lookup_part` `limit` | 1 to 100 |
| `lookup_part` `query` | 8 words |

### ngspice: refused netlists

ngspice's control language can run programs and read files. The server
checks each netlist before ngspice reads it, and refuses it with every
reason. The rules come from the ngspice-45 source (`src/frontend` unless
named, from the nixpkgs `ngspice.src` tarball, read 2026-12-02 and
2026-12-03). `tests/integration.py` sends each shape in `BYPASSES` and
requires a refusal; given the image's ngspice, it also runs each shape
directly and prints whether ngspice runs its payload.

- Control commands: only an allowlist (`CONTROL_COMMANDS` in
  `src/cad_tools/spice.py`): the analyses, `meas`, `print`, `let`, `set`,
  `echo`, `alter`, `fft` and the flow commands. Some commands that are not on
  the list, and why:
  - `shell` calls `system()` (`com_shell.c`).
  - `edit` runs an editor through `system()` (`inp.c`, `doedit`).
  - `bug` runs the mail program (`misccoms.c`).
  - `hardcopy` and `gnuplot` can call `system()` (`com_hardcopy.c`,
    `plotting/gnuplot.c`).
  - `aspice` and `rspice` start processes; `rspice` uses `rsh` (`aspice.c`).
  - `codemodel`, `osdi` and `use` load shared libraries.
  - `source`, `load`, `fopen`, `fread`, `snload`, `mc_source` and
    `circbyline` read files or add circuit lines.
  - `alias` can give a refused command an allowed name.
  - `cd`, `write`, `wrdata` and the other file writers are not necessary:
    read results from `print` and `meas`.
  A command name from a variable (`$cmd`) is not on the list either.
- A line that starts with `*#`, also with spaces before it: ngspice runs
  its text as a control command, also outside a `.control` block (`inp.c`,
  `inp_spsource`, "Special control lines outside of .control section").
  Tested with ngspice-45: `*#shell expr 40 + 2` printed 42.
- A backquote anywhere: ngspice runs the text between two backquotes as a
  shell command (`parser/backq.c`, `popen`).
- `pre_<command>`: ngspice runs it before it parses the circuit (`inp.c`).
  The part after `pre_` must be on the list.
- A first line that starts with `*ng_script`: the whole file is then
  control commands (`inp.c`).
- `<` and `>` in a control line: ngspice reads them as file redirection
  (`control.c`, `cp_redirect`). Compare with `gt`, `lt`, `ge`, `le` and `ne`
  (`parse.c`, the lexer).
- A `+` continuation line in a `.control` block.
- `.include`, `.inc` and `.lib` read files (`inpcom.c`). Put the models in
  the netlist. ngspice-45 has no `.osdi` card (the dot cards in
  `inpcom.c`); the `osdi` command is not on the list.
- A parameter that ends in `file` (`file=`, `input_file=`, `state_file=`,
  `process_file=`), in a circuit line or a control line (for example
  `altermod ... file=`). The XSPICE code models `filesource`, `xfer`,
  `d_source`, `d_state`, `table2D` and `table3D` read files through these
  parameters (`src/xspice/icm`).
- The code models `d_cosim` and `d_process`, and a `simulation=` parameter:
  `d_cosim` loads a shared library with `dlopen()`
  (`xspice/icm/digital/d_cosim/cfunc.mod`), and `d_process` starts a
  program (`xspice/icm/digital/d_process/cfunc.mod`).

The checker reads `;` as a command separator (`parser/lexical.c`). Outside
a `.control` block it joins a `+` line to the last line that is not a
comment, and it checks the joined line and each physical line.

What ngspice-45 did with each shape, run directly (2026-12-03): on a host
with `/bin/sh`, `shell`, `*#shell`, `pre_shell`, `alias p shell` and a
backquote ran their command; `$c` as a command name and `;` or `+` after
`echo` did not. In the image, with no `/bin/sh`, only the `*#` lines with
an allowed command and the `>` redirection ran; the others did not.

## jlcparts database

`lookup_part` reads the SQLite file at `JLCPARTS_DB` (default
`/data/jlcparts/cache.sqlite3`). Mount it read-only. When the file is not
there, `lookup_part` says so, and the other tools work.

- Source: jlcparts (<https://github.com/yaqwsx/jlcparts>, MIT licence, read
  at commit `7ef2c97e359d6d192ab2c7ae1fa3f3c3e5de2bd7`, 2026-06-23). Its
  workflow publishes `cache.sqlite3` as a split zip at
  `https://yaqwsx.github.io/jlcparts/data/cache.zip`
  (`.github/workflows/update_components.yaml`).
- Layout: the workflow converts the file to the "source-db-v2" layout before
  it publishes it (`jlcparts migratecache cache.sqlite3`; `jlcparts/sourceDb.py`).
  The server reads that layout (table `jlc_components`), and also the older
  layout (`components`, `jlcparts/partLib.py`). The `meta` table's `format`
  row tells them apart.
- A basic part has `library_type = 'base'`, an extended part `'expand'`.
  Parts with `present = 0` are no longer listed, and the server leaves them
  out.
- The age: the newest `fetched_at` in the file and the file's modification
  time, both in UTC. The newest `fetched_at` needs a scan of the table, so
  the server keeps it for each file (path, inode, size and modification
  time).
- Prices: jlcparts' web page shows the stored prices in USD
  (`web/src/componentTable.js`, `{pricePoint.price} USD`), so the fields
  are `unit_price_usd` and `usd`.
- Replace the file by rename (`os.replace` or `mv` in the same file
  system), never by a write into the file. The server opens it with
  `immutable=1`, which tells SQLite that the file does not change while it
  is open.

The mirror job that downloads the file to the cluster is not in this repo
(DIL-1092).

## Versions

The flake pins nixpkgs to `6dadaf4375be35033e1c84395adbd53ff5fded96`, the
commit in skrap's `flake.lock` and nix-config's `nixpkgs-cad` input
(nix-config `docs/cad/README.md`, "Versions"). From it (read with
`nix eval` and from the `versions` tool, 2026-12-02):

| Program | nixpkgs attribute and version | The program's own version line |
| -- | -- | -- |
| OpenSCAD | `openscad-unstable` 2021.01-unstable-2026-07-20 | OpenSCAD version 2026.07.20-unstable |
| ngspice | `ngspice` 45 | ngspice-45 |
| OrcaSlicer | `orca-slicer` 2.4.2 | OrcaSlicer-2.4.2 |
| MCP SDK | `python3Packages.mcp` 2.3.0 (Python 3.14.8) | |

skrap's dev shell uses the same attributes (`flake.nix` at skrap
`origin/main`) and lists the same versions (`docs/cad-tools.md`).
`pyproject.toml` names `mcp==2.3.0`; the Nix build checks it against
nixpkgs.

When skrap's lock moves nixpkgs, set the same commit in `flake.nix` here,
run `nix flake lock`, and update the table. nix-config `docs/cad/README.md`
has the steps for the desktop.

## Runtime contract

- Port 9000, Streamable HTTP at `/mcp`, stateless, JSON responses.
- The SDK turns on a DNS rebinding check when the server listens on a
  loopback address: then only `127.0.0.1` and `localhost` are allowed Host
  values, and other Host headers get 421 (mcp 2.3.0,
  `mcp/server/lowlevel/server.py`, `streamable_http_app`). This server
  listens on `0.0.0.0`, and the check is off unless
  `CAD_TOOLS_ALLOWED_HOSTS` gives the allowed Host values (comma-separated,
  `host:*` allows any port).
- Runs as uid/gid 1012 (`cad`). The root file system can be read-only;
  mount a writable volume (for example `emptyDir`) at `/tmp`.
- Needs no network at run time. Set `automountServiceAccountToken: false`
  and `enableServiceLinks: false`: OpenSCAD's `import()` can read any file
  in the pod. Set a memory limit and a size limit on the `/tmp` volume.
- No display: OpenSCAD renders PNGs through EGL with Mesa's software
  renderer (`__EGL_VENDOR_LIBRARY_FILENAMES`, the same as skrap's
  `openscad` wrapper). OrcaSlicer's CLI needs no display and no Xvfb. Both
  were tested with `--network none` and no `DISPLAY`.
- Fonts for OpenSCAD's `text()`: Liberation and DejaVu, through
  `FONTCONFIG_FILE`.
- Image size: 3.22 GB in Docker (2026-12-03; Nix closure 3.0 GiB,
  `nix path-info -rS`, 2026-12-02). The largest store paths are LLVM's libraries, OrcaSlicer,
  Mesa, WebKitGTK and OpenCascade, all run-time dependencies of the nixpkgs
  programs.

## Deployment

The image has no `PATH` and no shell. Its only program at a fixed path is
`/bin/cad-tools`, a link to the server's command; the entrypoint uses it.
Use it for the exec probes, because a store path changes with each build:

```yaml
readinessProbe:
  exec:
    command: ["/bin/cad-tools", "probe", "ready"]
livenessProbe:
  exec:
    command: ["/bin/cad-tools", "probe", "live"]
```

- `probe ready` connects to 127.0.0.1:9000 over TCP.
- `probe live` sends an MCP `initialize` and then `tools/list` to
  `http://127.0.0.1:9000/mcp`, reads the answer as JSON or as server-sent
  events, and requires the five tools.
- Each exits with 0 when it passes and 1 when it fails, with the reason on
  stderr. `--port` (default `CAD_TOOLS_PORT` or 9000) and `--timeout`
  (default 5 s) change them.
- The probes use only the Python standard library, not the MCP SDK. Each
  took about 0.25 s with `docker exec` (2026-12-03).
- When `CAD_TOOLS_ALLOWED_HOSTS` is set, include `127.0.0.1:*`: the live
  probe sends that Host value.
- `src/cad_tools/cli.py` chooses between the server and a probe;
  `src/cad_tools/probe.py` has the probes. `tests/test_probe.py` tests them
  against a JSON server, an SSE server and no server, and `just integration`
  runs both against the image, with the server up and with no server.

## Checks

The checks are `just` recipes; CI (`.github/workflows/cad-tools.yml`) runs
them. Run them in the dev shell, from this directory:

```sh
nix develop -c just lint          # ruff format and ruff check
nix develop -c just test          # nix build; the build runs the unit tests
nix develop -c just image         # build the image, load it as cad-tools:dev
nix develop -c just integration   # call every tool of cad-tools:dev
```

`integration` runs the image with the Deployment's limits: uid 1012,
`--read-only`, `--tmpfs /tmp`, `--network none` and no capabilities. Its
client (`tests/integration.py`) renders a 20 mm cube, simulates an RC
low-pass and checks f_c = 1591.55 Hz, sends each refused netlist shape,
checks that the image has no `/bin/sh` and that `/bin` has only
`cad-tools`, slices a 20 mm cube and checks the print time, layers and bed
temperature, and looks up a part in a small database in the jlcparts layout
(`tests/jlcparts_fixture.py`). Then the recipe runs both probes by their
fixed path, with the server up (they must pass) and in a container with no
server (they must fail).

CI has two jobs. `test` runs the four recipes on each pull request and push,
with read access only. `push` runs only on `main`, after `test`; it builds
the image again and pushes `ghcr.io/ryanjdillon/cad-tools` with the tags
`latest`, the date and `sha-<commit>`. Only `push` can write packages. Runs
on `main` wait for each other; a new push to a pull request cancels its old
run. The image label `org.opencontainers.image.revision` is the
commit.
