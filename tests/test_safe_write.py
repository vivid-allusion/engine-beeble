import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine_beeble.safe_write import write_atomic  # noqa: E402


def test_writes_whole_file_and_leaves_no_temporary(tmp_path):
    dest = tmp_path / "take.mp4"
    write_atomic(dest, b"abc")
    assert dest.read_bytes() == b"abc"
    assert [p.name for p in tmp_path.iterdir()] == ["take.mp4"]


def test_failed_write_leaves_no_file(tmp_path):
    dest = tmp_path / "take.mp4"
    with patch("builtins.open", side_effect=OSError("disk full")), pytest.raises(OSError):
        write_atomic(dest, b"abc")
    assert list(tmp_path.iterdir()) == []


def test_failed_move_removes_temporary(tmp_path):
    dest = tmp_path / "take.mp4"
    with patch("os.replace", side_effect=OSError("boom")), pytest.raises(OSError):
        write_atomic(dest, b"abc")
    assert list(tmp_path.iterdir()) == []
