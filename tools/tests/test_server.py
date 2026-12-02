"""The MCP surface: tool names and parameters, and input errors as results."""

import anyio
import pytest

from cad_tools.server import app


def call(name, **arguments):
    return anyio.run(app.call_tool, name, arguments)


def test_tools_and_parameters():
    tools = {t.name: t for t in anyio.run(app.list_tools)}
    assert sorted(tools) == [
        "lookup_part",
        "render_openscad",
        "simulate_spice",
        "slice",
        "versions",
    ]
    assert set(tools["render_openscad"].input_schema["properties"]) == {
        "source",
        "png",
        "stl",
        "imgsize",
        "camera",
        "timeout_s",
    }
    assert tools["render_openscad"].input_schema["required"] == ["source"]
    assert "stl_base64" in tools["slice"].input_schema["properties"]


@pytest.mark.parametrize(
    "name,arguments,message",
    [
        ("render_openscad", {"source": "cube(1);", "imgsize": "9999,1"}, "imgsize"),
        ("render_openscad", {"source": "cube(1);", "camera": "1,2"}, "camera"),
        ("render_openscad", {"source": ""}, "empty"),
        ("slice", {}, "exactly one"),
        ("slice", {"stl_base64": "x", "openscad_source": "cube(1);"}, "exactly one"),
        ("lookup_part", {}, "query or lcsc"),
        ("lookup_part", {"lcsc": "X1"}, "LCSC number"),
    ],
)
def test_input_error_is_a_result_with_its_message(
    name, arguments, message, tmp_path, monkeypatch
):
    monkeypatch.setenv("JLCPARTS_DB", str(tmp_path / "none.sqlite3"))
    result = call(name, **arguments)
    assert result.is_error
    assert message in result.structured_content["error"]


def test_spice_refusal_is_a_result():
    result = call("simulate_spice", netlist="t\n.control\nshell id\n.endc\n.end\n")
    assert result.is_error and "'shell'" in result.structured_content["refused"]


def test_missing_database_is_a_result(tmp_path, monkeypatch):
    monkeypatch.setenv("JLCPARTS_DB", str(tmp_path / "none.sqlite3"))
    result = call("lookup_part", query="100nF")
    assert result.is_error and "not there" in result.structured_content["error"]
