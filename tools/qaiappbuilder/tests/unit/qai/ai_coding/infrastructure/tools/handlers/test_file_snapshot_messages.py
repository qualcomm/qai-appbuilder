# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

from pathlib import Path

import pytest

from qai.ai_coding.infrastructure.tools.handlers._file_snapshot import (
    compute_snapshot,
    verify_snapshot,
)
from qai.ai_coding.infrastructure.tools.handlers._shared import ToolError


def _msg(path: Path, expected: str, **kw) -> str:
    with pytest.raises(ToolError) as ei:
        verify_snapshot(path, expected, **kw)
    return str(ei.value)


def test_matching_snapshot_passes(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("hello")
    verify_snapshot(f, compute_snapshot(f))


def test_prefix_only_is_reported_as_incomplete_not_as_someone_else(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("hello")
    snap = compute_snapshot(f)
    prefix = snap.split("-")[0] + "-" if "-" in snap else snap[:4]
    msg = _msg(f, prefix)
    assert "incomplete" in msg
    assert "someone else" not in msg
    assert snap in msg


def test_truncated_snapshot_is_incomplete(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("hello")
    snap = compute_snapshot(f)
    assert "incomplete" in _msg(f, snap[:-3])


def test_really_changed_file_mentions_own_writes_too(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("hello")
    old = compute_snapshot(f)
    f.write_text("changed content")
    msg = _msg(f, old)
    assert "has changed since it was last read" in msg
    assert "your own earlier" in msg
    assert "someone else" not in msg
    assert "NOTHING was written" in msg
