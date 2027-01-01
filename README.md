# cad-worker

The headless CAD toolchain that agents drive over MCP on the home k3s cluster
(Linear project P-DIL-53, "CAD core"). One image runs several servers; each
Deployment picks one by its args.

| Server | Command | Transport |
| --- | --- | --- |
| KiCad 10 ([KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server), SWIG backend) | `mcp-proxy --host 0.0.0.0 --port 9000 --stateless --pass-environment --cwd /srv/cad node /opt/kicad-mcp/dist/index.js` | stdio, served as Streamable HTTP at `/mcp` |
| cad-skidl (`cad-skidl/server.py`): one tool, `run_skidl`, runs a SKiDL script under `/srv/cad/<product>` | `--named-server skidl 'python /opt/cad-skidl/server.py'` on the kicad server's mcp-proxy | stdio, served as Streamable HTTP at `/servers/skidl/mcp` |
| [build123d-mcp](https://github.com/pzfreo/build123d-mcp) | `build123d-mcp --transport http --host 0.0.0.0 --port 9000` | Streamable HTTP at `/mcp` |
| [Sculta](https://github.com/wrong-nebula/sculta) (`sculta-mcp`, 4 tools: `eval`, `inspect`, `tx`, `export`) | `mcp-proxy --host 0.0.0.0 --port 9000 --stateless --cwd <dir> -- /usr/local/bin/sculta-mcp --root <dir>` (the `--` stops mcp-proxy from reading `--root` as its own option) | stdio, served as Streamable HTTP at `/mcp` |

Also on `PATH` for CI jobs: `kicad-cli`, `python` with `pcbnew`, `build123d`,
`skidl`, `fastroute` and `sculta`.

`tools/` holds a second image, `ghcr.io/ryanjdillon/cad-tools`, built with
Nix: one MCP server with tools for OpenSCAD, ngspice, OrcaSlicer and an LCSC
part lookup. `tools/README.md` describes it. It has its own CI workflow,
`.github/workflows/cad-tools.yml`, and does not change this image.

## Versions

- KiCad 10.0.8 (`kicad/kicad:10.0.8-full`, pinned by digest, 3D models included).
  It is the same version as the laconchita desktop. The desktop and this image
  must be at least as new as the newest product repo, because an older KiCad
  cannot open a file from a newer one (nix-config `docs/cad/README.md`,
  "Versions"). Update this image and the desktop together.
- KiCAD-MCP-Server is cloned by tag and checked against the tag's commit SHA.
  `patches/kicad-mcp-freerouting-cmd.patch` adds a `FREEROUTING_CMD` option to
  its `autoroute` and `check_freerouting` tools. The image sets it to
  `fastroute`, so the tools need no Java. In that mode `autoroute` also passes
  the board's minimum track width (from the project's design rules) as
  `--router.min_trace_width_um`. Without it, a neck-down at a pin can go below
  the board's minimum, and KiCad's DRC reports a `track_width` error. The
  setting only limits neck-downs; it changes no other track (fastroute 0.1.14,
  `fr-settings/src/settings.rs`). Remove the patch when the server has
  the option upstream. When you move the tag, apply the patch again and run the
  server's `tests/test_freerouting.py`.
- [fastroute](https://github.com/parisxmas/fastroute) 0.1.14, a Rust port of
  Freerouting with the same command line. The release tarball is pinned by the
  SHA256 in the release's `SHA256SUMS.txt`. Keep the same version as the skrap
  dev shell.
- [Sculta](https://github.com/wrong-nebula/sculta) 0.6.0 (MIT): `sculta` and
  `sculta-mcp` from the static musl release tarball, pinned by the SHA256 in
  the release's `sculta-linux-x86_64-musl.sha256`. Always start `sculta-mcp`
  with `--root`: it limits the files that `eval`, `export` and `load()` write
  or read to that directory. Do not run the upstream README's agent setup
  script; this image is the install.
- Every Python package is pinned with hashes: edit `requirements.in` or
  `mcp-proxy.in`, then recompile the locks with the image's own Python:

  ```sh
  docker run --rm -u 0 -v $PWD:/w -w /w -e HOME=/tmp --entrypoint sh cad-worker:dev -c \
    'python3 -m venv /tmp/pt && /tmp/pt/bin/pip -q install pip-tools &&
     for f in requirements mcp-proxy; do
       /tmp/pt/bin/pip-compile -q --generate-hashes --allow-unsafe --strip-extras -o $f.lock $f.in
     done'
  ```

  mcp-proxy has its own venv because it needs mcp 1.x while build123d-mcp needs
  mcp 2.x.
- The CI workflow is pinned to a commit of `ryanjdillon/workflows`.

## Runtime contract

- Runs as uid/gid 1012, `cad`, the host's user that owns `/srv/cad`.
- `HOME` is `/tmp/home`; mount a writable volume at `/tmp`. The entrypoint seeds
  KiCad's global library tables there (and the 9.0 link SKiDL needs).
- Project files live under `/srv/cad/<product>`, a hostPath shared with the
  laconchita desktop.
- The image gives no sudo rights (sudo is not setuid and no user is in the
  sudo group), and it has no setuid/setgid binaries and no file capabilities. The
  Deployment must still set `allowPrivilegeEscalation: false`,
  `readOnlyRootFilesystem: true` and drop all capabilities: the servers execute
  agent-written code.
- kinet2pcb 1.1.4 (SKiDL's `generate_pcb()`) reads KiCad's footprint table
  but skips every library in it: it compares the quoted type `"KiCad"` with
  `kicad`. Pass the libraries directly:
  `generate_pcb(fp_libs=[os.environ["KICAD10_FOOTPRINT_DIR"]])`.
- SKiDL writes `<script>.log` and `.erc` files into its working directory at
  import time. Run it from a scratch directory (or the product's build
  directory), not from a read-only path or a directory you want kept clean.

## Local smoke test

```sh
docker build -t cad-worker:dev .
docker run --rm --tmpfs /tmp cad-worker:dev kicad-cli version
```
