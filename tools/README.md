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
| `simulate_spice` | `netlist`, `timeout_s` (60) | exit code; each `name = value` line of `meas` and `print` as a number; the end of stdout and stderr |
| `slice` | `stl_base64` or `openscad_source`; `vendor`, `printer`, `process`, `filament`, `bed_type`; `return_gcode` (false); `timeout_s` (300) | print time, filament (mm, cm3, g), layers, height, first-layer bed temperature, slicer warnings; G-code on request |
| `lookup_part` | `query` or `lcsc`; `category`, `package`, `basic_only`, `in_stock`, `limit` (10) | LCSC number, manufacturer part number, description, package, stock, basic or extended, unit price and price breaks; the database's age |
| `versions` | none | each program's own version line, the nixpkgs versions and commit, the database path |

An input fault (for example a bad `imgsize`) gives an error result with the
reason. The SDK hides the text of other exceptions from the client (mcp
2.3.0, `mcp/server/mcpserver/tools/base.py`, `Tool.run`), so the tools
return input faults as results.

### How each tool runs

Each call gets a new directory in `/tmp`, removed after the call. `HOME` is
in that directory. stdin is `/dev/null`. Output goes to temporary files, and
a result keeps the last 8000 bytes of each. Each program runs in its own
process group, and a timeout kills the group. At most `CAD_TOOLS_MAX_JOBS`
programs (default 2) run at the same time; other calls wait.
`src/cad_tools/process.py` has this code.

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
  statistics come from the comment block at the end of the G-code.
- jlcparts: SQLite, opened read-only and immutable for each call, with a
  20 s limit for each query.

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
| `lookup_part` `limit` | 1 to 100 |

### ngspice: refused netlists

ngspice's control language can run programs and read files. The server
checks each netlist before ngspice reads it, and refuses it with every
reason. The rules come from the ngspice-45 source (`src/frontend`, from the
nixpkgs `ngspice.src` tarball, read 2026-12-02):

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
- A backquote anywhere: ngspice runs the text between two backquotes as a
  shell command (`parser/backq.c`, `popen`).
- `pre_<command>`: ngspice runs it before it parses the circuit (`inp.c`).
  The part after `pre_` must be on the list.
- A first line that starts with `*ng_script`: the whole file is then
  control commands (`inp.c`).
- `.include`, `.inc` and `.lib` read files (`inpcom.c`). Put the models in
  the netlist.
- A parameter that ends in `file` (`file=`, `input_file=`): XSPICE models
  such as `filesource` read their data from a file.

The checker reads `;` as a command separator (`parser/lexical.c`) and joins
`+` continuation lines first. Output redirection (`print v(1) > x`) is not
refused; it can write only where the pod can write, which is `/tmp`.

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
  time, both in UTC.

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
- Needs no network at run time. Set `automountServiceAccountToken: false`:
  OpenSCAD's `import()` can read any file in the pod.
- No display: OpenSCAD renders PNGs through EGL with Mesa's software
  renderer (`__EGL_VENDOR_LIBRARY_FILENAMES`, the same as skrap's
  `openscad` wrapper). OrcaSlicer's CLI needs no display and no Xvfb. Both
  were tested with `--network none` and no `DISPLAY`.
- Fonts for OpenSCAD's `text()`: Liberation and DejaVu, through
  `FONTCONFIG_FILE`.
- Image size: 3.18 GB in Docker (Nix closure 3.0 GiB, `nix path-info -rS`,
  2026-12-02). The largest store paths are LLVM's libraries, OrcaSlicer,
  Mesa, WebKitGTK and OpenCascade, all run-time dependencies of the nixpkgs
  programs.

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
low-pass and checks f_c = 1591.55 Hz, checks a refused netlist, slices a
20 mm cube, and looks up a part in a small database in the jlcparts layout
(`tests/jlcparts_fixture.py`).

CI builds the image on each pull request and does not push it. On `main` it
pushes `ghcr.io/ryanjdillon/cad-tools` with the tags `latest`, the date and
`sha-<commit>`. The image label `org.opencontainers.image.revision` is the
commit.
