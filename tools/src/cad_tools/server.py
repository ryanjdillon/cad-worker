"""cad-tools: one MCP server with one tool for each CAD command-line program.

Tools: render_openscad (OpenSCAD), simulate_spice (ngspice), slice
(OrcaSlicer), lookup_part (a jlcparts SQLite database) and versions.

Each call is complete in itself: the inputs come inline, the call runs in its
own scratch directory under /tmp, and the server keeps no state between
calls. The server speaks Streamable HTTP in stateless mode with JSON
responses, so any replica can answer any request.
"""

import argparse
import base64
import binascii
import functools
import json
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, ImageContent, TextContent

from cad_tools import openscad, parts, slicer, spice
from cad_tools.process import (
    Busy,
    Deadline,
    clamp_timeout,
    read_capped,
    read_ends,
    run,
    scratch_dir,
)

# Inputs come inline, and an STL in base64 is a third larger than the file.
MAX_REQUEST_BYTES = 16 * 1024 * 1024

app = MCPServer(
    "cad-tools",
    instructions=(
        "CAD command-line tools. Every input is inline and every call stands"
        " alone: no files are shared and nothing stays between calls."
        " render_openscad: OpenSCAD source to a PNG (and an STL on request)."
        " simulate_spice: an ngspice netlist in batch mode; put the analyses"
        " and meas/print commands in a .control block. slice: an STL or"
        " OpenSCAD source through OrcaSlicer, for print time and filament use."
        " lookup_part: JLCPCB/LCSC parts from the jlcparts database."
    ),
)


def _result(
    data: dict, error: bool = False, extra: list | None = None
) -> CallToolResult:
    text = TextContent(type="text", text=json.dumps(data, indent=1))
    return CallToolResult(
        content=[*(extra or []), text], structured_content=data, is_error=error
    )


def input_errors(fn):
    """Return a ValueError or Busy as an error result with its message.

    The SDK hides the message of any exception other than its own ToolError
    from the client (mcp 2.3.0, mcp/server/mcpserver/tools/base.py, Tool.run).
    A ValueError here is a fault in the input, and the caller needs the
    message to correct it.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, Busy) as error:
            return _result({"error": str(error)}, error=True)

    return wrapper


def _run_fields(run_result) -> dict:
    return {
        "exit_code": run_result.exit_code,
        "timed_out": run_result.timed_out,
        "stdout": run_result.stdout,
        "stderr": run_result.stderr,
    }


@app.tool()
@input_errors
def render_openscad(
    source: str,
    png: bool = True,
    stl: bool = False,
    imgsize: str = "800,600",
    camera: str | None = None,
    timeout_s: int = 120,
) -> CallToolResult:
    """Render OpenSCAD source with OpenSCAD and return a PNG and the geometry.

    Args:
        source: the complete .scad source (at most 1 MB). No other files are
            available: put every module into the source.
        png: return a PNG as image content.
        stl: also return a binary STL in base64 (only when it is at most
            5 MB; else only its size).
        imgsize: PNG width,height in pixels, each 16 to 2048.
        camera: optional camera for the PNG: translate_x,y,z,rot_x,y,z,dist
            or eye_x,y,z,center_x,y,z. Without it the view fits the part.
        timeout_s: seconds before the run is stopped (at most 600).

    Returns the bounding box in mm, the facet and vertex counts, and on a
    failure the exit code and the end of stderr.
    """
    size = openscad.parse_imgsize(imgsize) if png else None
    view = openscad.parse_camera(camera) if (png and camera) else None
    with scratch_dir() as work:
        out = openscad.render(
            source, work, clamp_timeout(timeout_s, 120), size, view, stl=stl
        )
    data = {"geometry": openscad.geometry(out.summary), **_run_fields(out.run)}
    data.pop("stdout")
    if out.run.exit_code != 0:
        return _result(data, error=True)
    images = []
    if png:
        if out.png is None and out.png_file_bytes:
            data["png"] = (
                f"{out.png_file_bytes} bytes, over the {openscad.MAX_PNG_BYTES} limit"
            )
        elif out.png is None:
            data["png"] = "OpenSCAD wrote no PNG"
        else:
            data["png"] = f"{size[0]}x{size[1]}, {len(out.png)} bytes"
            images.append(
                ImageContent(
                    type="image",
                    data=base64.b64encode(out.png).decode(),
                    mime_type="image/png",
                )
            )
    if stl:
        if out.stl is None and out.stl_file_bytes:
            data["stl"] = {
                "error": f"the ASCII STL has {out.stl_file_bytes} bytes; over the"
                f" {openscad.MAX_ASCII_STL_BYTES}-byte limit"
            }
        elif out.stl is None:
            data["stl"] = {"error": "OpenSCAD wrote no STL (a 2D part has none)"}
        else:
            data["stl"] = {
                "bytes": len(out.stl),
                "triangles": openscad.stl_triangles(out.stl),
            }
            if len(out.stl) <= openscad.MAX_STL_BYTES:
                data["stl"]["base64"] = base64.b64encode(out.stl).decode()
            else:
                data["stl"]["note"] = (
                    f"over the {openscad.MAX_STL_BYTES}-byte limit; not returned"
                )
    # The text content is for a reader; the full STL is only in structured
    # content.
    summary = {k: v for k, v in data.items() if k != "stl"}
    if stl:
        summary["stl"] = {k: v for k, v in data["stl"].items() if k != "base64"}
    result = _result(summary, extra=images)
    result.structured_content = data
    return result


@app.tool()
@input_errors
def simulate_spice(netlist: str, timeout_s: int = 60) -> CallToolResult:
    """Simulate a SPICE netlist with ngspice in batch mode (ngspice -b -n).

    Args:
        netlist: the complete netlist (at most 1 MB): a title line, the
            circuit, the models, and a .control ... .endc block with the
            analyses and meas or print commands. .include and .lib are
            refused: put the models in the netlist.
        timeout_s: seconds before the run is stopped (at most 600).

    Returns the exit code, the `name = value` results of meas and print as
    numbers, and the end of stdout and stderr. A netlist with a command that
    can run a program, load a library or read a file is refused.
    """
    try:
        spice.check_netlist(netlist)
    except ValueError as error:
        return _result({"refused": str(error)}, error=True)
    with scratch_dir() as work:
        out = spice.simulate(netlist, work, clamp_timeout(timeout_s, 60))
    data = {"values": spice.values(out.stdout_full), **_run_fields(out)}
    return _result(data, error=out.exit_code != 0)


@app.tool(name="slice")
@input_errors
def slice_part(
    stl_base64: str | None = None,
    openscad_source: str | None = None,
    vendor: str = slicer.DEFAULT_VENDOR,
    printer: str = slicer.DEFAULT_MACHINE,
    process: str = slicer.DEFAULT_PROCESS,
    filament: str = slicer.DEFAULT_FILAMENT,
    bed_type: str = slicer.DEFAULT_BED_TYPE,
    return_gcode: bool = False,
    timeout_s: int = 300,
) -> CallToolResult:
    """Slice a part with OrcaSlicer and return the print statistics.

    Give exactly one of stl_base64 or openscad_source.

    Args:
        stl_base64: an STL (binary or ASCII) in base64, at most 10 MB.
        openscad_source: OpenSCAD source; the tool renders it to an STL first.
        vendor: the OrcaSlicer profile vendor, for example Voron.
        printer: the bundled machine profile name.
        process: the bundled process profile name.
        filament: the bundled filament profile name (the vendor's or
            OrcaFilamentLibrary's).
        bed_type: Cool Plate, Engineering Plate, High Temp Plate, Textured
            PEI Plate, Supertack Plate or Textured Cool Plate.
        return_gcode: also return the G-code text (only up to 5 MB).
        timeout_s: seconds for the whole call, OpenSCAD and OrcaSlicer
            together (at most 600).

    Returns the estimated print time, the filament use in mm, cm3 and g, the
    layer count, the height, the first-layer bed temperature and the slicer
    warnings.
    """
    if bool(stl_base64) == bool(openscad_source):
        raise ValueError("give exactly one of stl_base64 or openscad_source")
    settings = slicer.profiles(vendor, printer, process, filament, bed_type)
    deadline = Deadline(clamp_timeout(timeout_s, 300))
    with scratch_dir() as work:
        if stl_base64:
            # Base64 from a client can have line breaks.
            text = "".join(stl_base64.split())
            if len(text) > slicer.MAX_STL_BYTES * 4 // 3 + 4:
                raise ValueError(f"the STL is over {slicer.MAX_STL_BYTES} bytes")
            try:
                stl = base64.b64decode(text, validate=True)
            except binascii.Error as error:
                raise ValueError(f"stl_base64 is not base64: {error}") from None
            (work / "part.stl").write_bytes(openscad.binary_stl(stl))
        else:
            out = openscad.render(openscad_source, work, deadline.left(), stl=True)
            if out.run.exit_code != 0 or out.stl is None:
                fields = _run_fields(out.run)
                fields.pop("stdout")
                return _result({"step": "openscad", **fields}, error=True)
            (work / "part.stl").write_bytes(out.stl)
        run_result = slicer.slice_stl(
            work / "part.stl", settings, work, deadline.left()
        )
        gcode_path, result_path = (
            work / "out" / "plate_1.gcode",
            work / "out" / "result.json",
        )
        result = {}
        raw = read_capped(result_path, 1_000_000)
        if raw:
            try:
                result = json.loads(raw)
            except ValueError:
                pass
        if run_result.exit_code != 0 or not gcode_path.is_file():
            fields = _run_fields(run_result)
            fields["result"] = result.get("error_string")
            # The reason is often only in OrcaSlicer's debug log.
            log = work / "00000.log"
            if log.is_file():
                fields["debug_log_tail"] = read_ends(log, 0, 4000)
            return _result({"step": "orca-slicer", **fields}, error=True)
        ends = read_ends(gcode_path, slicer.GCODE_HEAD_BYTES, slicer.GCODE_END_BYTES)
        data = slicer.stats(ends, result)
        data["gcode_bytes"] = gcode_path.stat().st_size
        if return_gcode:
            gcode = read_capped(gcode_path, slicer.MAX_GCODE_BYTES)
            if gcode is not None:
                data["gcode"] = gcode.decode("utf-8", "replace")
            else:
                data["gcode_note"] = (
                    f"over the {slicer.MAX_GCODE_BYTES}-byte limit; not returned"
                )
    return _result(data)


@app.tool()
@input_errors
def lookup_part(
    query: str | None = None,
    lcsc: str | None = None,
    category: str | None = None,
    package: str | None = None,
    basic_only: bool = False,
    in_stock: bool = False,
    limit: int = 10,
) -> CallToolResult:
    """Find JLCPCB/LCSC parts in the jlcparts database (read-only).

    Args:
        query: words that must all be in the part number, description,
            package or manufacturer, for example "100nF 50V X7R".
        lcsc: an LCSC number, for example C1525.
        category: text in the category or subcategory, for example
            "Capacitors".
        package: text in the package, for example 0603.
        basic_only: only basic parts.
        in_stock: only parts with stock.
        limit: the most parts to return (1 to 100).

    Returns the parts (LCSC number, manufacturer part number, description,
    package, stock, basic or extended, unit price and price breaks as
    jlcparts stores them) and the age of the database. Basic parts come
    first, then by stock.
    """
    try:
        found = parts.lookup(
            query, lcsc, category, package, basic_only, in_stock, limit
        )
    except parts.DatabaseMissing as error:
        return _result({"error": str(error)}, error=True)
    return _result(found)


def _version_line(cmd: list[str], marker: str = "") -> str:
    """The first output line of cmd that has marker in it."""
    with scratch_dir() as work:
        # OrcaSlicer writes a log into its working directory, also for --help.
        # No job slot: a version check is short, and it must answer also
        # when the server is busy.
        out = run(cmd, work, 60, queue=False)
    for line in (out.stdout + out.stderr).splitlines():
        if line.strip() and marker in line:
            return line.strip("* ").strip()
    return ""


@app.tool()
def versions() -> CallToolResult:
    """The versions of the CAD programs in this server.

    Returns each program's own version line, the nixpkgs package versions
    and commit that the image was built from, and the jlcparts database
    path and whether it is there.
    """
    db = parts.database_path()
    return _result(
        {
            "openscad": _version_line([openscad.program(), "--version"]),
            "ngspice": _version_line([spice.program(), "--version"], "ngspice-"),
            "orca_slicer": _version_line([slicer.program(), "--help"]),
            "nixpkgs": json.loads(os.environ.get("CAD_TOOLS_NIXPKGS", "{}")),
            "jlcparts_db": {"path": str(db), "present": db.is_file()},
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="cad-tools MCP server")
    parser.add_argument(
        "--transport", choices=["streamable-http", "stdio"], default="streamable-http"
    )
    parser.add_argument("--host", default=os.environ.get("CAD_TOOLS_HOST", "0.0.0.0"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("CAD_TOOLS_PORT", "9000"))
    )
    args = parser.parse_args()
    if args.transport == "stdio":
        app.run()
        return
    # The SDK turns on its DNS rebinding check, with 127.0.0.1 and localhost
    # as the only allowed Host values, when the host is a loopback address
    # (mcp 2.3.0, mcp/server/lowlevel/server.py, streamable_http_app). Another
    # Host header then gets 421. The check protects a server on a desktop from a
    # web page. This server is in a cluster behind the gateway, so the check
    # is on only when CAD_TOOLS_ALLOWED_HOSTS names the Host values.
    allowed = [h for h in os.environ.get("CAD_TOOLS_ALLOWED_HOSTS", "").split(",") if h]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(allowed), allowed_hosts=allowed
    )
    app.run(
        "streamable-http",
        host=args.host,
        port=args.port,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_REQUEST_BYTES,
        transport_security=security,
    )


if __name__ == "__main__":
    main()
