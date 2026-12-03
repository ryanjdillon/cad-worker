"""Profile merging and G-code statistics of the slice tool."""

import json

import pytest

from cad_tools import slicer


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def root(tmp_path, monkeypatch):
    base = tmp_path / "profiles"
    write(
        base / "V" / "machine" / "base.json",
        {"name": "base", "instantiation": "false", "bed": "1", "nozzle": "0.4"},
    )
    write(
        base / "V" / "machine" / "m.json", {"name": "M", "inherits": "base", "bed": "2"}
    )
    write(
        base / "V" / "process" / "p.json", {"name": "P", "compatible_printers": ["M"]}
    )
    write(
        base / "V" / "process" / "q.json", {"name": "Q", "compatible_printers": ["X"]}
    )
    write(
        base / "OrcaFilamentLibrary" / "filament" / "f.json", {"name": "F", "t": "250"}
    )
    slicer._index.cache_clear()
    monkeypatch.setenv("CAD_TOOLS_ORCA_PROFILES", str(base))
    yield base
    slicer._index.cache_clear()


def test_profiles_merge_the_inherits_chain(root):
    merged = slicer.profiles("V", "M", "P", "F", "High Temp Plate")
    assert merged["machine"] == {
        "name": "M",
        "instantiation": "false",
        "bed": "2",
        "nozzle": "0.4",
    }
    assert merged["process"]["curr_bed_type"] == "High Temp Plate"
    assert merged["filament"]["t"] == "250"


def test_unknown_profile_lists_names(root):
    with pytest.raises(ValueError, match="some names: M"):
        slicer.profiles("V", "Nope", "P", "F", "High Temp Plate")


def test_incompatible_process_is_refused(root):
    with pytest.raises(ValueError, match="compatible_printers"):
        slicer.profiles("V", "M", "Q", "F", "High Temp Plate")


@pytest.mark.parametrize("vendor,machine", [("../x", "M"), ("V", "a/b"), ("Nope", "M")])
def test_bad_names_are_refused(root, vendor, machine):
    with pytest.raises(ValueError):
        slicer.profiles(vendor, machine, "P", "F", "High Temp Plate")


def test_bad_bed_type_is_refused(root):
    with pytest.raises(ValueError, match="bed_type"):
        slicer.profiles("V", "M", "P", "F", "Glass")


def test_stats_from_gcode():
    # The blocks as OrcaSlicer 2.4.2 wrote them for a 20 mm cube.
    gcode = "\n".join(
        [
            "; HEADER_BLOCK_START",
            "; total layer number: 100",
            "; max_z_height: 20.00",
            "; HEADER_BLOCK_END",
            "M190 S105",
            "M140 S100 ; set bed temperature",
            "; filament used [mm] = 1232.72",
            "; filament used [cm3] = 2.97",
            "; filament used [g] = 3.08",
            "; total layers count = 100",
            "; estimated printing time (normal mode) = 1h 2m 3s",
            "; CONFIG_BLOCK_START",
            "; cool_plate_temp_initial_layer = 0",
            "; curr_bed_type = High Temp Plate",
            "; hot_plate_temp_initial_layer = 110,100",
            '; printer_settings_id = "M"',
            "; CONFIG_BLOCK_END",
        ]
    )
    stats = slicer.stats(gcode, {"sliced_plates": [{"warning_message": "w"}]})
    assert stats["print_time_s"] == 3723
    assert stats["filament_g"] == 3.08
    assert stats["layers"] == 100
    assert stats["max_z_mm"] == 20.0
    # From the config block for the bed type, not from M190/M140.
    assert stats["bed_temp_first_layer_c"] == 110
    assert stats["printer"] == "M"
    assert stats["warnings"] == ["w"]


def test_layers_from_the_header_when_the_end_has_none():
    stats = slicer.stats("; total layer number: 7\n", {})
    assert stats["layers"] == 7 and stats["bed_temp_first_layer_c"] is None


def test_unknown_filament_lists_library_names(root):
    with pytest.raises(ValueError, match="some names: F"):
        slicer.profiles("V", "M", "P", "Nope", "High Temp Plate")
