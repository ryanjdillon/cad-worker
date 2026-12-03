"""Render OpenSCAD source to a PNG and an STL.

One OpenSCAD run writes every output: `-o` can be given more than one time,
and the format of each output comes from its file extension. The run also
writes a JSON summary (`--summary all --summary-file`) with the bounding box
and the facet count, so the server does not parse the STL for them.

`--export-format binstl` would apply to every output, also the PNG, so the
run writes an ASCII STL and `binary_stl` converts it.
"""

import json
import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from cad_tools.process import Run, read_capped, run


def program() -> str:
    """The openscad executable; CAD_TOOLS_OPENSCAD names it (the image sets it)."""
    return os.environ.get("CAD_TOOLS_OPENSCAD", "openscad")


MAX_SOURCE_BYTES = 1_000_000
MAX_PNG_BYTES = 5_000_000
MAX_STL_BYTES = 5_000_000
# OpenSCAD writes an ASCII STL, about five times the size of the binary one.
# A larger file is not read.
MAX_ASCII_STL_BYTES = 64_000_000
MAX_SUMMARY_BYTES = 1_000_000
MIN_IMAGE_SIDE, MAX_IMAGE_SIDE = 16, 2048
NUMBER = r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?"


@dataclass
class Render:
    """The outputs of one OpenSCAD run."""

    run: Run
    summary: dict = field(default_factory=dict)
    png: bytes | None = None
    stl: bytes | None = None
    # The sizes of the files that OpenSCAD wrote, also when too large to read.
    png_file_bytes: int = 0
    stl_file_bytes: int = 0


def parse_imgsize(imgsize: str | list[int] | tuple[int, int]) -> tuple[int, int]:
    """Width and height of the PNG, each from MIN_IMAGE_SIDE to MAX_IMAGE_SIDE."""
    if isinstance(imgsize, str):
        parts = imgsize.replace("x", ",").split(",")
    else:
        parts = list(imgsize)
    try:
        width, height = (int(p) for p in parts)
    except TypeError, ValueError:
        raise ValueError(f"imgsize must be 'width,height'; not {imgsize!r}") from None
    for side in (width, height):
        if not MIN_IMAGE_SIDE <= side <= MAX_IMAGE_SIDE:
            raise ValueError(
                f"imgsize sides must be {MIN_IMAGE_SIDE} to {MAX_IMAGE_SIDE} px;"
                f" not {width}x{height}"
            )
    return width, height


def parse_camera(camera: str) -> str:
    """A camera value for --camera: 7 numbers (translate, rotate, distance)
    or 6 numbers (eye, center), separated by commas."""
    parts = [p.strip() for p in camera.split(",")]
    if len(parts) not in (6, 7) or not all(re.fullmatch(NUMBER, p) for p in parts):
        raise ValueError(
            "camera must be 7 numbers (translate_x,y,z,rot_x,y,z,distance)"
            f" or 6 numbers (eye_x,y,z,center_x,y,z); not {camera!r}"
        )
    return ",".join(parts)


def check_source(source: str) -> bytes:
    """The source as UTF-8, refused when empty or too large."""
    data = source.encode("utf-8")
    if not data.strip():
        raise ValueError("source is empty")
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError(
            f"source has {len(data)} bytes; the limit is {MAX_SOURCE_BYTES}"
        )
    return data


def command(
    png_size: tuple[int, int] | None, camera: str | None, stl: bool
) -> list[str]:
    """The OpenSCAD command line for the outputs; the source is part.scad."""
    cmd = [program()]
    # With no -o, OpenSCAD opens its GUI. A call with neither output still
    # gets the geometry, from an STL that it does not return.
    if stl or not png_size:
        cmd += ["-o", "part.stl"]
    if png_size:
        cmd += ["-o", "part.png", f"--imgsize={png_size[0]},{png_size[1]}"]
        if camera:
            cmd += [f"--camera={camera}"]
        else:
            cmd += ["--viewall", "--autocenter"]
    # --render takes a value (`openscad --help`: `--render arg`), so it must
    # not come just before the .scad file, or OpenSCAD reads the file name as
    # that value.
    cmd += ["--render", "--summary", "all", "--summary-file", "summary.json"]
    return cmd + ["part.scad"]


def render(
    source: str,
    work: Path,
    timeout_s: int,
    png_size: tuple[int, int] | None = None,
    camera: str | None = None,
    stl: bool = False,
) -> Render:
    """Run OpenSCAD on source in the directory work."""
    (work / "part.scad").write_bytes(check_source(source))
    result = Render(run(command(png_size, camera, stl), work, timeout_s))
    summary = read_capped(work / "summary.json", MAX_SUMMARY_BYTES)
    if summary:
        try:
            result.summary = json.loads(summary)
        except ValueError:
            result.summary = {}
    if result.run.exit_code != 0:
        return result
    png_path, stl_path = work / "part.png", work / "part.stl"
    if png_size and png_path.is_file():
        result.png_file_bytes = png_path.stat().st_size
        result.png = read_capped(png_path, MAX_PNG_BYTES)
    if stl and stl_path.is_file():
        result.stl_file_bytes = stl_path.stat().st_size
        data = read_capped(stl_path, MAX_ASCII_STL_BYTES)
        result.stl = binary_stl(data) if data is not None else None
    return result


def geometry(summary: dict) -> dict:
    """The bounding box, facets and vertices from an OpenSCAD summary."""
    geo = summary.get("geometry") or {}
    box = geo.get("bounding_box") or {}
    return {
        "dimensions": geo.get("dimensions"),
        "bounding_box_mm": {k: box.get(k) for k in ("min", "max", "size")}
        if box
        else None,
        "facets": geo.get("facets"),
        "vertices": geo.get("vertices"),
    }


VERTEX = re.compile(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)")


def binary_stl(data: bytes) -> bytes:
    """A binary STL from an ASCII or binary STL.

    A binary STL has an 80-byte header, a uint32 triangle count, then 50
    bytes for each triangle: normal, three vertices, attribute. The normals
    are left at zero; slicers and viewers compute them from the vertices.
    """
    if not data.lstrip().startswith(b"solid") or b"facet" not in data[:4096]:
        return data
    coords = [tuple(float(v) for v in m.groups()) for m in VERTEX.finditer(data)]
    if len(coords) % 3:
        raise ValueError("ASCII STL has a vertex count that is not a multiple of 3")
    count = len(coords) // 3
    out = bytearray(b"cad-tools binary STL".ljust(80, b" "))
    out += struct.pack("<I", count)
    for i in range(count):
        a, b, c = coords[3 * i : 3 * i + 3]
        out += struct.pack("<12fH", 0, 0, 0, *a, *b, *c, 0)
    return bytes(out)


def stl_triangles(data: bytes) -> int:
    """The triangle count of a binary STL; ValueError if it is not one."""
    if len(data) < 84:
        raise ValueError("STL is shorter than a binary STL header")
    (count,) = struct.unpack_from("<I", data, 80)
    if len(data) != 84 + 50 * count:
        raise ValueError(f"binary STL has {len(data)} bytes for {count} triangles")
    return count
