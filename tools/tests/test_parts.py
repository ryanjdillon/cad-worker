"""lookup_part against small databases in both jlcparts layouts."""

import os

import pytest
from jlcparts_fixture import write_legacy, write_v2

from cad_tools.parts import DatabaseMissing, lookup, parse_lcsc, parse_price


@pytest.fixture(params=["v2", "legacy"])
def db(request, tmp_path):
    path = tmp_path / "cache.sqlite3"
    (write_v2 if request.param == "v2" else write_legacy)(path)
    return path


def test_lookup_by_lcsc(db):
    found = lookup(lcsc="C1001", path=db)
    (part,) = found["parts"]
    assert part["lcsc"] == "C1001"
    assert part["mfr_part"] == "TEST-C0603-100N"
    assert part["library"] == "basic"
    assert part["unit_price_usd"] == 0.0021
    assert part["price_breaks"][1] == {"from": 100, "to": None, "usd": 0.0015}
    assert found["database"]["newest_fetch_utc"] == "2026-11-30T00:00:00+00:00"


def test_query_words_must_all_match_and_basic_comes_first(db):
    found = lookup(query="100nF capacitor", path=db)
    assert [p["lcsc"] for p in found["parts"]] == ["C1001", "C1002"]


def test_filters(db):
    assert [
        p["lcsc"] for p in lookup(query="100nF", package="0402", path=db)["parts"]
    ] == ["C1002"]
    assert lookup(query="resistor", in_stock=True, path=db)["parts"] == []
    assert (
        lookup(query="capacitor", basic_only=True, path=db)["parts"][0]["lcsc"]
        == "C1001"
    )
    assert len(lookup(query="1", category="Resist", path=db)["parts"]) == 1


def test_part_that_is_not_listed_is_left_out(tmp_path):
    path = tmp_path / "v2.sqlite3"
    write_v2(path)
    assert lookup(lcsc="C1004", path=path)["parts"] == []


def test_like_wildcards_are_literal(db):
    # As a wildcard, "%" would match "10k 1%".
    assert lookup(query="10%", path=db)["parts"] == []
    assert len(lookup(query="1%", path=db)["parts"]) == 1


def test_formats_are_detected(tmp_path):
    v2, legacy = tmp_path / "a.sqlite3", tmp_path / "b.sqlite3"
    write_v2(v2)
    write_legacy(legacy)
    assert lookup(lcsc="C1001", path=v2)["database"]["format"] == "source-db-v2"
    assert lookup(lcsc="C1001", path=legacy)["database"]["format"] == "legacy"


def test_missing_database_says_so(tmp_path):
    with pytest.raises(DatabaseMissing, match="not there"):
        lookup(query="x", path=tmp_path / "none.sqlite3")


def test_needs_query_or_lcsc(db):
    with pytest.raises(ValueError, match="query or lcsc"):
        lookup(path=db)


@pytest.mark.parametrize(
    "text,number", [("C25804", 25804), ("c1", 1), (" 1525 ", 1525)]
)
def test_parse_lcsc(text, number):
    assert parse_lcsc(text) == number


@pytest.mark.parametrize("text", ["X25804", "C", "C12a", "C1;DROP"])
def test_parse_lcsc_refused(text):
    with pytest.raises(ValueError):
        parse_lcsc(text)


def test_parse_price_skips_bad_breaks():
    assert parse_price("1-9:0.5,bad,10-:0.4") == [
        {"from": 1, "to": 9, "usd": 0.5},
        {"from": 10, "to": None, "usd": 0.4},
    ]


def test_more_than_eight_words_are_refused(db):
    with pytest.raises(ValueError, match="9 words"):
        lookup(query="a b c d e f g h i", path=db)


def test_database_age_is_read_again_for_a_new_file(tmp_path):
    path = tmp_path / "cache.sqlite3"
    write_v2(path)
    first = lookup(lcsc="C1001", path=path)["database"]["newest_fetch_utc"]
    # The mirror job replaces the file by rename: a new inode.
    new = tmp_path / "new.sqlite3"
    write_v2(new, fetched_at=1796083200)
    os.replace(new, path)
    second = lookup(lcsc="C1001", path=path)["database"]["newest_fetch_utc"]
    assert first == "2026-11-30T00:00:00+00:00"
    assert second == "2026-12-01T00:00:00+00:00"
