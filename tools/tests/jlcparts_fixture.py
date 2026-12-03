"""Write a small jlcparts database for the tests.

    python tests/jlcparts_fixture.py OUT.sqlite3 [--legacy]

The schemas are copied from jlcparts commit
7ef2c97e359d6d192ab2c7ae1fa3f3c3e5de2bd7: source-db-v2 from
jlcparts/sourceDb.py (SourceDb.createSchema), legacy from jlcparts/partLib.py
(PartLibraryDb.__init__, with the columns that its migrations add). The part
rows are made up for the tests; they are not real stock or prices.
"""

import argparse
import sqlite3
from pathlib import Path

V2_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jlc_components (
    lcsc INTEGER PRIMARY KEY NOT NULL,
    fetched_at INTEGER NOT NULL,
    present INTEGER NOT NULL,
    sync_seen INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    mfr TEXT NOT NULL,
    package TEXT NOT NULL,
    joints INTEGER NOT NULL,
    manufacturer TEXT NOT NULL,
    library_type TEXT NOT NULL,
    preferred INTEGER NOT NULL,
    last_on_stock INTEGER NOT NULL,
    description TEXT NOT NULL,
    datasheet TEXT NOT NULL,
    stock INTEGER NOT NULL,
    price TEXT NOT NULL,
    attributes TEXT NOT NULL,
    rohs INTEGER,
    eccn TEXT NOT NULL,
    assembly INTEGER,
    assembly_process TEXT,
    assembly_mode TEXT,
    website_component_id TEXT,
    attrition TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lcsc_components (
    lcsc INTEGER PRIMARY KEY NOT NULL,
    fetched_at INTEGER NOT NULL,
    manufacturer TEXT NOT NULL,
    attributes TEXT NOT NULL,
    image TEXT,
    url_slug TEXT
);
INSERT INTO meta(key, value) VALUES ('format', 'source-db-v2');
"""

LEGACY_SCHEMA = """
CREATE TABLE IF NOT EXISTS components (
    lcsc INTEGER PRIMARY KEY NOT NULL,
    category_id INTEGER NOT NULL,
    mfr TEXT NOT NULL,
    package TEXT NOT NULL,
    joints INTEGER NOT NULL,
    manufacturer_id INTEGER NOT NULL,
    basic INTEGER NOT NULL,
    preferred INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL,
    datasheet TEXT NOT NULL,
    stock INTEGER NOT NULL,
    price TEXT NOT NULL,
    last_update INTEGER NOT NULL,
    extra TEXT,
    flag INTEGER NOT NULL DEFAULT 0,
    last_on_stock INTEGER NOT NULL DEFAULT 0,
    jlc_extra TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS manufacturers (
    id INTEGER PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    UNIQUE (id, name)
);
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    UNIQUE (id, category, subcategory)
);
"""

# 2026-11-30T00:00:00Z
FETCHED_AT = 1795996800

# (lcsc, category, subcategory, mfr, package, manufacturer, library_type,
#  preferred, description, stock, price, present)
PARTS = [
    (
        1001,
        "Capacitors",
        "Multilayer Ceramic Capacitors MLCC - SMD/SMT",
        "TEST-C0603-100N",
        "0603",
        "TestCap",
        "base",
        0,
        "100nF 50V X7R 0603 capacitor",
        5000,
        "1-99:0.0021,100-:0.0015",
        1,
    ),
    (
        1002,
        "Capacitors",
        "Multilayer Ceramic Capacitors MLCC - SMD/SMT",
        "TEST-C0402-100N",
        "0402",
        "TestCap",
        "expand",
        0,
        "100nF 16V X5R 0402 capacitor",
        90000,
        "1-:0.0009",
        1,
    ),
    (
        1003,
        "Resistors",
        "Chip Resistor - Surface Mount",
        "TEST-R0603-10K",
        "0603",
        "TestRes",
        "expand",
        1,
        "10k 1% 0603 resistor",
        0,
        "1-:0.0004",
        1,
    ),
    (
        1004,
        "Resistors",
        "Chip Resistor - Surface Mount",
        "TEST-R0603-1K_OLD",
        "0603",
        "TestRes",
        "base",
        0,
        "1k 1% 0603 resistor, no longer listed",
        10,
        "1-:0.0004",
        0,
    ),
]


def write_v2(path: Path, fetched_at: int = FETCHED_AT) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(V2_SCHEMA)
    for lcsc, cat, sub, mfr, pkg, man, lib, pref, desc, stock, price, present in PARTS:
        conn.execute(
            """INSERT INTO jlc_components (lcsc, fetched_at, present, category,
               subcategory, mfr, package, joints, manufacturer, library_type,
               preferred, last_on_stock, description, datasheet, stock, price,
               attributes, eccn, attrition)
               VALUES (?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?, 0, ?, '', ?, ?,
                       '{}', '', '{}')""",
            (
                lcsc,
                fetched_at,
                present,
                cat,
                sub,
                mfr,
                pkg,
                man,
                lib,
                pref,
                desc,
                stock,
                price,
            ),
        )
    conn.commit()
    conn.close()


def write_legacy(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    categories, manufacturers = {}, {}
    for lcsc, cat, sub, mfr, pkg, man, lib, pref, desc, stock, price, present in PARTS:
        if not present:
            continue
        cat_id = categories.setdefault((cat, sub), len(categories) + 1)
        man_id = manufacturers.setdefault(man, len(manufacturers) + 1)
        conn.execute(
            """INSERT INTO components (lcsc, category_id, mfr, package, joints,
               manufacturer_id, basic, preferred, description, datasheet, stock,
               price, last_update) VALUES (?, ?, ?, ?, 2, ?, ?, ?, ?, '', ?, ?, ?)""",
            (
                lcsc,
                cat_id,
                mfr,
                pkg,
                man_id,
                int(lib == "base"),
                pref,
                desc,
                stock,
                price,
                FETCHED_AT,
            ),
        )
    conn.executemany(
        "INSERT INTO categories VALUES (?, ?, ?)",
        [(i, c, s) for (c, s), i in categories.items()],
    )
    conn.executemany(
        "INSERT INTO manufacturers VALUES (?, ?)",
        [(i, m) for m, i in manufacturers.items()],
    )
    conn.commit()
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--legacy", action="store_true")
    args = parser.parse_args()
    (write_legacy if args.legacy else write_v2)(args.out)
