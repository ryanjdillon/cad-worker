"""Slice an STL with OrcaSlicer's command line and its bundled profiles.

The defaults are the owner's printer, the same profiles as skrap's
mech/slicer/config.toml (skrap docs/cad-tools.md, "Slicer config"): Voron
2.4 350 with a 0.4 mm nozzle, "0.20mm Standard @Voron", "Generic ASA
@System" and the "High Temp Plate" bed.

The command line takes only complete profiles. A bundled profile names its
parent in `inherits`, and the CLI does not read the parents (OrcaSlicer
2.4.2 src/OrcaSlicer.cpp, load_config_file). `profiles` merges each chain
from the root down, as skrap's mech/orca.py does.

The command line needs no display, no GPU and no network (skrap
docs/cad-tools.md, "OrcaSlicer"; tested again in this image with
`--network none` and no DISPLAY). It writes result.json and a debug log to
its working directory, so it runs in the call's scratch directory.
"""

import json
import os
import re
from functools import cache
from pathlib import Path

from cad_tools.process import Run, run


def program() -> str:
    """The orca-slicer executable; CAD_TOOLS_ORCA names it (the image sets it)."""
    return os.environ.get("CAD_TOOLS_ORCA", "orca-slicer")


DEFAULT_VENDOR = "Voron"
DEFAULT_MACHINE = "Voron 2.4 350 0.4 nozzle"
DEFAULT_PROCESS = "0.20mm Standard @Voron"
DEFAULT_FILAMENT = "Generic ASA @System"
DEFAULT_BED_TYPE = "High Temp Plate"
# The bed types the CLI accepts and the filament key of each one's
# first-layer bed temperature: OrcaSlicer 2.4.2 src/libslic3r/PrintConfig.cpp
# (s_keys_map_BedType) and PrintConfig.hpp (get_bed_temp_1st_layer_key), as
# in skrap's mech/orca.py. The G-code's config block has every key.
BED_TEMP_KEYS = {
    "Cool Plate": "cool_plate_temp_initial_layer",
    "Engineering Plate": "eng_plate_temp_initial_layer",
    "High Temp Plate": "hot_plate_temp_initial_layer",
    "Textured PEI Plate": "textured_plate_temp_initial_layer",
    "Supertack Plate": "supertack_plate_temp_initial_layer",
    "Textured Cool Plate": "textured_cool_plate_temp_initial_layer",
}
BED_TYPES = tuple(BED_TEMP_KEYS)
# Bundled filaments of a printer vendor can inherit from this library; the
# GUI loads it first (OrcaSlicer 2.4.2 src/libslic3r/PresetBundle.cpp).
FILAMENT_LIBRARY = "OrcaFilamentLibrary"
MAX_STL_BYTES = 10_000_000
MAX_GCODE_BYTES = 5_000_000
# The statistics are in the G-code's header block and in the comment and
# config blocks at its end. For a 20 mm cube, the part from the comment
# block to the end was 20770 bytes.
GCODE_HEAD_BYTES = 16 * 1024
GCODE_END_BYTES = 256 * 1024


def profiles_root() -> Path:
    """The directory of OrcaSlicer's bundled profiles."""
    root = os.environ.get("CAD_TOOLS_ORCA_PROFILES")
    if not root:
        raise RuntimeError("CAD_TOOLS_ORCA_PROFILES is not set")
    return Path(root)


def _check_name(kind: str, name: str) -> None:
    if not name or "/" in name or name.startswith("."):
        raise ValueError(f"{kind} {name!r} is not a profile name")


@cache
def _index(kind_dir: Path) -> dict[str, dict]:
    """Map each profile name of one kind to its JSON.

    The bundled profiles are read-only files in the image, so the index does
    not change while the server runs.
    """
    profiles = {}
    for path in sorted(kind_dir.rglob("*.json")):
        try:
            data = json.loads(path.read_text())
        except ValueError:
            continue
        if isinstance(data, dict) and "name" in data:
            profiles[data["name"]] = data
    return profiles


def _flatten(profiles: dict, name: str, seen: tuple = ()) -> dict:
    """Merge a profile with its `inherits` chain, the root first."""
    if name not in profiles:
        raise ValueError(f"no bundled profile {name!r}")
    if name in seen:
        raise ValueError(f"inherits loop at {name!r}")
    data = profiles[name]
    parent = data.get("inherits")
    merged = _flatten(profiles, parent, (*seen, name)) if parent else {}
    merged.update({k: v for k, v in data.items() if k != "inherits"})
    return merged


def _found(vendor: str, kind: str) -> dict[str, dict]:
    """The bundled profiles of one vendor and kind, by name."""
    found = _index(profiles_root() / vendor / kind)
    if kind == "filament" and vendor != FILAMENT_LIBRARY:
        found = _index(profiles_root() / FILAMENT_LIBRARY / kind) | found
    return found


def names(vendor: str, kind: str) -> list[str]:
    """The names of the profiles that the GUI shows (instantiation is not
    "false"), to list in errors."""
    return sorted(
        n
        for n, d in _found(vendor, kind).items()
        if d.get("instantiation", "true") != "false"
    )


def profiles(vendor, machine, process, filament, bed_type) -> dict[str, dict]:
    """Complete machine, process and filament profiles; ValueError if not found."""
    root = profiles_root()
    for kind, name in (
        ("vendor", vendor),
        ("machine", machine),
        ("process", process),
        ("filament", filament),
    ):
        _check_name(kind, name)
    if not (root / vendor).is_dir():
        raise ValueError(f"no bundled vendor {vendor!r}")
    if bed_type not in BED_TYPES:
        raise ValueError(
            f"bed_type must be one of {', '.join(BED_TYPES)}; not {bed_type!r}"
        )
    merged = {}
    for kind, name in (
        ("machine", machine),
        ("process", process),
        ("filament", filament),
    ):
        found = _found(vendor, kind)
        if name not in found:
            choices = ", ".join(names(vendor, kind)[:40])
            raise ValueError(
                f"no {kind} profile {name!r} for {vendor}; some names: {choices}"
            )
        merged[kind] = _flatten(found, name)
    # The CLI takes the bed type from the process file. With none it uses
    # "Cool Plate", where many filaments give a bed temperature of 0 (skrap
    # docs/cad-tools.md, "Slicer config").
    merged["process"]["curr_bed_type"] = bed_type
    compatible = merged["process"].get("compatible_printers") or []
    if compatible and machine not in compatible:
        raise ValueError(
            f"process {process!r} does not list {machine!r} in compatible_printers;"
            " the CLI refuses the slice"
        )
    return merged


def slice_stl(stl: Path, settings: dict[str, dict], work: Path, timeout_s: int) -> Run:
    """Run OrcaSlicer on stl in the directory work; G-code goes to work/out."""
    for kind, data in settings.items():
        (work / f"{kind}.json").write_text(json.dumps(data))
    (work / "data").mkdir()
    cmd = [
        program(),
        # An empty data directory, so the slice reads no user presets.
        "--datadir",
        "data",
        "--load-settings",
        "machine.json;process.json",
        "--load-filaments",
        "filament.json",
        "--arrange",
        "1",
        "--ensure-on-bed",
        "--slice",
        "0",
        "--outputdir",
        "out",
        stl.name,
    ]
    return run(cmd, work, timeout_s)


def _seconds(text: str) -> int:
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * units[u] for n, u in re.findall(r"(\d+)([dhms])", text))


def stats(gcode: str, result: dict) -> dict:
    """Print time, filament use, layers and the first-layer bed temperature
    from the G-code's header, comment and config blocks.

    gcode can be only the start and the end of the file (process.read_ends).
    """

    def value(key):
        found = re.search(rf"^; {re.escape(key)} = (.+)$", gcode, re.MULTILINE)
        return found.group(1).strip().strip('"') if found else None

    def number(key, kind=float):
        text = value(key)
        try:
            # A value per filament is comma-separated; take the first.
            return kind(text.split(",")[0]) if text is not None else None
        except ValueError:
            return None

    time_text = value("estimated printing time (normal mode)")
    max_z = re.search(r"^; max_z_height: ([\d.]+)", gcode, re.MULTILINE)
    bed_type = value("curr_bed_type")
    bed_key = BED_TEMP_KEYS.get(bed_type or "")
    layers = number("total layers count", int)
    if layers is None:
        header = re.search(r"^; total layer number: (\d+)", gcode, re.MULTILINE)
        layers = int(header.group(1)) if header else None
    return {
        "printer": value("printer_settings_id"),
        "process": value("print_settings_id"),
        "filament": value("filament_settings_id"),
        "bed_type": bed_type,
        # From the config block: the first M140/M190 in the G-code can come
        # from the printer's start G-code and differ from the filament value.
        "bed_temp_first_layer_c": number(bed_key, int) if bed_key else None,
        "print_time": time_text,
        "print_time_s": _seconds(time_text) if time_text else None,
        "filament_mm": number("filament used [mm]"),
        "filament_cm3": number("filament used [cm3]"),
        "filament_g": number("filament used [g]"),
        "layers": layers,
        "max_z_mm": float(max_z.group(1)) if max_z else None,
        "warnings": [
            p.get("warning_message", "")
            for p in result.get("sliced_plates", [])
            if p.get("warning_message")
        ],
    }
