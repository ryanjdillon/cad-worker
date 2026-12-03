"""The limits of process.run."""

import time

import pytest

from cad_tools import process
from cad_tools.process import clamp_timeout, read_capped, read_ends, run


def test_timeout_kills_the_process_group(tmp_path):
    start = time.monotonic()
    # The child sleeps in the background; killing only the shell would
    # leave it, and the call would still return in time. The marker file
    # shows that the child was killed too.
    result = run(["sh", "-c", "(sleep 3; touch late) & sleep 30"], tmp_path, 1)
    assert result.timed_out and result.exit_code is None
    assert time.monotonic() - start < 10
    time.sleep(3.5)
    assert not (tmp_path / "late").exists()


def test_output_is_cut_to_the_tail(tmp_path):
    result = run(
        ["sh", "-c", "head -c 20000 /dev/zero | tr '\\0' a; echo END"], tmp_path, 10
    )
    assert result.exit_code == 0
    assert len(result.stdout) == 8000 and result.stdout.endswith("END\n")


def test_invalid_utf8_is_decoded_leniently(tmp_path):
    result = run(["sh", "-c", "printf '\\377ok' >&2; exit 3"], tmp_path, 10)
    assert result.exit_code == 3 and result.stderr.endswith("ok")


def test_clamp_timeout():
    assert clamp_timeout(0, 5) == 1
    assert clamp_timeout(10_000, 5) == 600
    assert clamp_timeout(None, 5) == 5


def test_busy_when_no_job_slot_is_free(tmp_path):
    taken = 0
    while process._jobs.acquire(blocking=False):
        taken += 1
    try:
        with pytest.raises(process.Busy, match="busy"):
            run(["true"], tmp_path, 5, wait_s=0.1)
        # A version check takes no slot.
        assert run(["true"], tmp_path, 5, queue=False).exit_code == 0
    finally:
        for _ in range(taken):
            process._jobs.release()


def test_a_large_file_is_stopped_by_rlimit_fsize(tmp_path):
    over = process.MAX_FILE_BYTES // (1024 * 1024) + 1
    result = run(["sh", "-c", f"head -c {over}M /dev/zero > big"], tmp_path, 60)
    assert result.exit_code != 0
    assert (tmp_path / "big").stat().st_size == process.MAX_FILE_BYTES


def test_the_program_gets_a_minimal_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "x")
    result = run(["sh", "-c", "env"], tmp_path, 10)
    names = {line.split("=", 1)[0] for line in result.stdout.splitlines()}
    assert "SECRET_TOKEN" not in names
    assert {"HOME", "TMPDIR"} <= names
    assert names <= {*process.MINIMAL_ENV, "HOME", "TMPDIR", "PWD", "SHLVL", "_"}


def test_full_stdout_is_kept_on_request(tmp_path):
    result = run(
        ["sh", "-c", "head -c 20000 /dev/zero | tr '\\0' a; echo END"],
        tmp_path,
        10,
        capture_bytes=1_000_000,
    )
    assert len(result.stdout_full) == 20004 and len(result.stdout) == 8000


def test_read_capped(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"x" * 100)
    assert read_capped(path, 100) == b"x" * 100
    assert read_capped(path, 99) is None
    assert read_capped(tmp_path / "none", 100) is None


def test_read_ends(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"HEAD" + b"x" * 1000 + b"TAIL")
    assert read_ends(path, 4, 4) == "HEAD\nTAIL"
    assert read_ends(path, 2000, 2000).startswith("HEADxx")
