"""The limits of process.run."""

import time

from cad_tools.process import clamp_timeout, run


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
