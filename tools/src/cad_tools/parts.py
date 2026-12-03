"""Look up JLCPCB/LCSC parts in a read-only jlcparts database.

jlcparts (github.com/yaqwsx/jlcparts, MIT) publishes its parts database as
cache.sqlite3, split into a zip at yaqwsx.github.io/jlcparts/data/cache.zip
(.github/workflows/update_components.yaml). The workflow converts the file
to the "source-db-v2" format before it publishes it (`jlcparts migratecache
cache.sqlite3`), so the published file has the v2 layout. The layouts here
are from jlcparts commit 7ef2c97e359d6d192ab2c7ae1fa3f3c3e5de2bd7
(2026-06-23):

- source-db-v2 (jlcparts/sourceDb.py, SourceDb.createSchema): the table
  `jlc_components`, one row for each part, and `meta` with
  format = "source-db-v2". `library_type` is "base" for a basic part and
  "expand" for an extended part (_normalizeLibraryType). `present` is 0 for
  a part that JLCPCB no longer lists.
- legacy (jlcparts/partLib.py, PartLibraryDb): `components` with
  `basic` = 1 for a basic part, and `categories` and `manufacturers`.

In both, `lcsc` is the LCSC number without its "C" (partLib.py, lcscToDb),
and `price` is "qFrom-qTo:unitPrice,..." (sourceDb.py, _priceRangesToCsv).
jlcparts' web page shows these prices in USD (web/src/componentTable.js,
"{pricePoint.price} USD"; web/src/jlc.js).

The database is opened read-only and immutable for each call: the server
never writes it, and a new file from the mirror job is read by the next call.
`immutable=1` tells SQLite that the file does not change while it is open,
so the mirror job must replace the file by rename (os.replace), never write
into it.
"""

import os
import re
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_DB = "/data/jlcparts/cache.sqlite3"
SOURCE_DB_FORMAT = "source-db-v2"
MAX_LIMIT = 100
MAX_QUERY_S = 20
MAX_WORDS = 8
LCSC = re.compile(r"^C?(\d{1,12})$", re.IGNORECASE)

V2_SELECT = """
    SELECT lcsc, mfr, manufacturer, description, package, category, subcategory,
           stock, price, library_type = 'base' AS basic, preferred, datasheet
    FROM jlc_components WHERE present = 1
"""
V2_TEXT = "(mfr || ' ' || description || ' ' || package || ' ' || manufacturer)"
V2_CATEGORY = "(category || ' ' || subcategory)"
LEGACY_SELECT = """
    SELECT c.lcsc, c.mfr, m.name AS manufacturer, c.description, c.package,
           cat.category, cat.subcategory, c.stock, c.price, c.basic,
           c.preferred, c.datasheet
    FROM components c
    LEFT JOIN manufacturers m ON c.manufacturer_id = m.id
    LEFT JOIN categories cat ON c.category_id = cat.id
    WHERE 1 = 1
"""
LEGACY_TEXT = (
    "(c.mfr || ' ' || c.description || ' ' || c.package || ' ' || COALESCE(m.name, ''))"
)
LEGACY_CATEGORY = "(cat.category || ' ' || cat.subcategory)"


class DatabaseMissing(Exception):
    """The parts database file is not there."""


def database_path() -> Path:
    return Path(os.environ.get("JLCPARTS_DB", DEFAULT_DB))


def parse_lcsc(lcsc: str) -> int:
    """The number of an LCSC part number such as C25804; ValueError if not one."""
    found = LCSC.match(lcsc.strip())
    if not found:
        raise ValueError(f"{lcsc!r} is not an LCSC number such as C25804")
    return int(found.group(1))


def parse_price(text: str) -> list[dict]:
    """Price breaks from jlcparts' price text; skips a break it cannot read."""
    breaks = []
    for item in (text or "").split(","):
        try:
            quantity, price = item.split(":")
            low, high = quantity.split("-")
            breaks.append(
                {
                    "from": int(low),
                    "to": int(high) if high else None,
                    "usd": float(price),
                }
            )
        except ValueError:
            continue
    return sorted(breaks, key=lambda b: b["from"])


def _like(text: str) -> str:
    """A LIKE pattern that matches text as a substring, with no wildcards."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _time_limit(conn: sqlite3.Connection, seconds: float) -> None:
    """Stop a query that runs longer than seconds; SQLite calls the handler
    every 10000 steps, and the query then fails with "interrupted"."""
    deadline = time.monotonic() + seconds
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)


def _connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise DatabaseMissing(
            f"the jlcparts database {path} is not there; lookup_part needs the"
            " mirror volume (set JLCPARTS_DB). The other tools work without it."
        )
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _format(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'format'").fetchone()
    except sqlite3.Error:
        row = None
    return SOURCE_DB_FORMAT if row and row[0] == SOURCE_DB_FORMAT else "legacy"


# The newest fetch time of each database file: a full scan, so it is kept
# for each (path, inode, size, modification time).
_newest: dict[tuple, str | None] = {}


def database_info(conn: sqlite3.Connection, path: Path, fmt: str) -> dict:
    """The format and age of the database: the newest fetch time and the
    file's modification time, both in UTC. The newest fetch time is None
    when its scan takes more than MAX_QUERY_S."""
    stat = path.stat()
    key = (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if key not in _newest:
        table, column = (
            ("jlc_components", "fetched_at")
            if fmt == SOURCE_DB_FORMAT
            else ("components", "last_update")
        )
        _time_limit(conn, MAX_QUERY_S)
        try:
            value = conn.execute(f"SELECT MAX({column}) FROM {table}").fetchone()[0]
            _newest[key] = (
                datetime.fromtimestamp(int(value), UTC).isoformat() if value else None
            )
        except sqlite3.OperationalError:
            return _info(path, fmt, None, stat.st_mtime)
    return _info(path, fmt, _newest[key], stat.st_mtime)


def _info(path: Path, fmt: str, newest: str | None, mtime: float) -> dict:
    return {
        "path": str(path),
        "format": fmt,
        "newest_fetch_utc": newest,
        "file_mtime_utc": datetime.fromtimestamp(mtime, UTC).isoformat(),
    }


def _part(row: sqlite3.Row) -> dict:
    prices = parse_price(row["price"])
    return {
        "lcsc": f"C{row['lcsc']}",
        "mfr_part": row["mfr"],
        "manufacturer": row["manufacturer"],
        "description": row["description"],
        "package": row["package"],
        "category": f"{row['category']} / {row['subcategory']}",
        "stock": row["stock"],
        "library": "basic" if row["basic"] else "extended",
        "preferred": bool(row["preferred"]),
        # The price break with the lowest quantity.
        "unit_price_usd": prices[0]["usd"] if prices else None,
        "price_breaks": prices,
        "datasheet": row["datasheet"],
    }


def lookup(
    query: str | None = None,
    lcsc: str | None = None,
    category: str | None = None,
    package: str | None = None,
    basic_only: bool = False,
    in_stock: bool = False,
    limit: int = 10,
    path: Path | None = None,
) -> dict:
    """Find parts by LCSC number or by words in the part number, description,
    package and manufacturer. Basic parts come first, then by stock."""
    if not (query and query.strip()) and not lcsc:
        raise ValueError("give query or lcsc")
    words = (query or "").split()
    if len(words) > MAX_WORDS:
        raise ValueError(f"query has {len(words)} words; the limit is {MAX_WORDS}")
    limit = max(1, min(int(limit), MAX_LIMIT))
    number = parse_lcsc(lcsc) if lcsc else None
    path = path or database_path()
    conn = _connect(path)
    try:
        fmt = _format(conn)
        v2 = fmt == SOURCE_DB_FORMAT
        sql = V2_SELECT if v2 else LEGACY_SELECT
        prefix = "" if v2 else "c."
        args: list = []
        if number is not None:
            sql += f" AND {prefix}lcsc = ?"
            args.append(number)
        for word in words:
            sql += f" AND {V2_TEXT if v2 else LEGACY_TEXT} LIKE ? ESCAPE '\\'"
            args.append(_like(word))
        if category:
            sql += f" AND {V2_CATEGORY if v2 else LEGACY_CATEGORY} LIKE ? ESCAPE '\\'"
            args.append(_like(category))
        if package:
            sql += f" AND {prefix}package LIKE ? ESCAPE '\\'"
            args.append(_like(package))
        if basic_only:
            sql += " AND library_type = 'base'" if v2 else " AND c.basic = 1"
        if in_stock:
            sql += f" AND {prefix}stock > 0"
        sql += f" ORDER BY basic DESC, preferred DESC, {prefix}stock DESC LIMIT ?"
        args.append(limit)
        _time_limit(conn, MAX_QUERY_S)
        try:
            rows = conn.execute(sql, args).fetchall()
        except sqlite3.OperationalError as error:
            if "interrupted" in str(error):
                raise ValueError(
                    f"the search took more than {MAX_QUERY_S} s; give more words,"
                    " a category or a package"
                ) from None
            raise
        return {
            "database": database_info(conn, path, fmt),
            "parts": [_part(r) for r in rows],
        }
    finally:
        conn.close()
