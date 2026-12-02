"""Input checks and STL handling of render_openscad."""

import struct

import pytest

from cad_tools.openscad import (
    binary_stl,
    check_source,
    command,
    geometry,
    parse_camera,
    parse_imgsize,
    stl_triangles,
)

ASCII_STL = b"""solid t
 facet normal 0 0 1
  outer loop
   vertex 0 0 0
   vertex 1 0 0
   vertex 0 1 0
  endloop
 endfacet
endsolid t
"""


@pytest.mark.parametrize("value", ["800,600", "800x600", [800, 600], (800, 600)])
def test_imgsize_forms(value):
    assert parse_imgsize(value) == (800, 600)


@pytest.mark.parametrize("value", ["800", "0,600", "5000,600", "a,b", [1, 2, 3]])
def test_imgsize_refused(value):
    with pytest.raises(ValueError):
        parse_imgsize(value)


def test_camera_forms():
    assert parse_camera("0,0,0,55,0,25,140") == "0,0,0,55,0,25,140"
    assert parse_camera("10, 10, 10, 0, 0, 0") == "10,10,10,0,0,0"


@pytest.mark.parametrize(
    "value", ["1,2,3", "1,2,3,4,5,6,x", "1;2;3;4;5;6", "--o=x,1,2,3,4,5"]
)
def test_camera_refused(value):
    with pytest.raises(ValueError):
        parse_camera(value)


def test_source_limits():
    with pytest.raises(ValueError, match="empty"):
        check_source(" ")
    with pytest.raises(ValueError, match="limit"):
        check_source("x" * 1_000_001)
    assert check_source("cube(1);") == b"cube(1);"


def test_ascii_stl_becomes_binary():
    data = binary_stl(ASCII_STL)
    assert stl_triangles(data) == 1
    assert struct.unpack_from("<9f", data, 84 + 12) == (0, 0, 0, 1, 0, 0, 0, 1, 0)


def test_binary_stl_is_kept():
    data = binary_stl(ASCII_STL)
    assert binary_stl(data) == data


def test_bad_binary_stl():
    with pytest.raises(ValueError):
        stl_triangles(b"x" * 90)


def test_geometry_from_summary():
    summary = {
        "geometry": {
            "bounding_box": {"min": [0, 0, 0], "max": [1, 2, 3], "size": [1, 2, 3]},
            "dimensions": 3,
            "facets": 12,
            "vertices": 8,
        }
    }
    assert geometry(summary)["bounding_box_mm"]["size"] == [1, 2, 3]
    assert geometry({})["bounding_box_mm"] is None


def test_command_always_has_an_output():
    # With no -o, OpenSCAD opens its GUI.
    assert command(None, None, False)[1:3] == ["-o", "part.stl"]


def test_command_for_png_and_stl():
    cmd = command((400, 300), None, True)
    assert cmd[1:5] == ["-o", "part.stl", "-o", "part.png"]
    assert "--viewall" in cmd and cmd[-1] == "part.scad"
    # --render takes a value, so it must not come just before the file.
    assert cmd[-2] != "--render"


def test_command_with_camera_does_not_fit_the_view():
    cmd = command((400, 300), "0,0,0,55,0,25,140", False)
    assert "--camera=0,0,0,55,0,25,140" in cmd and "--viewall" not in cmd
    assert "part.stl" not in cmd
