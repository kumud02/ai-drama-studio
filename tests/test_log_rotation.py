"""scripts/rotate_log.sh keeps logs under logs/ and bounds their size."""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rotate_log.sh"


def _rotate(
    log: Path, max_bytes: int = 10, keep: int = 3, *options: str
) -> None:
    subprocess.run(
        ["bash", str(SCRIPT), str(log), str(max_bytes), str(keep), *options],
        check=True,
    )


def test_rotates_at_the_limit_and_keeps_three_generations(tmp_path):
    log = tmp_path / "server.log"
    log.write_text("the current log contents")
    for index, text in ((1, "one"), (2, "two"), (3, "three")):
        (tmp_path / f"server.log.{index}").write_text(text)

    _rotate(log)

    assert not log.exists()
    assert (tmp_path / "server.log.1").read_text() == "the current log contents"
    assert (tmp_path / "server.log.2").read_text() == "one"
    assert (tmp_path / "server.log.3").read_text() == "two"
    assert not (tmp_path / "server.log.4").exists()


def test_a_small_log_is_left_alone(tmp_path):
    log = tmp_path / "server.log"
    log.write_text("short")

    _rotate(log, max_bytes=100)

    assert log.read_text() == "short"
    assert not (tmp_path / "server.log.1").exists()


def test_missing_log_is_a_no_op(tmp_path):
    _rotate(tmp_path / "server.log")  # no file, no error


def test_copy_truncate_keeps_the_writer_attached(tmp_path):
    log = tmp_path / "server.log"
    log.write_text("the running server's output")

    _rotate(log, 10, 3, "--copy-truncate")

    assert log.read_text() == ""
    assert (tmp_path / "server.log.1").read_text() == "the running server's output"
    # A process holding the old fd appends at the new end of the file.
    with log.open("a") as handle:
        handle.write("next line")
    assert log.read_text() == "next line"
