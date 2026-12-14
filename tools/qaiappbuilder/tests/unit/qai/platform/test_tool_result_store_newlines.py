# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The saved copy of an oversized tool result is byte-for-byte the output.

``Path.write_text`` with the default ``newline=None`` turns every ``\\n`` into the
platform line separator. On Windows a child process's ``\\r\\n`` output therefore
became ``\\r\\r\\n`` in the saved file (a blank line between every line when read back).
On Linux / macOS the default is a no-op, which is why this only showed on Windows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from qai.ai_coding.infrastructure.tools.tool_result_store import (
    FileSystemToolResultStore,
)

pytestmark = pytest.mark.unit


def _saved(tmp_path: Path, output: str) -> bytes:
    store = FileSystemToolResultStore(root=tmp_path, head_bytes=100, tail_bytes=100)
    result = store.store(output, tool_name="exec", context_hint="stdout", force=True)
    assert result.stored_path is not None
    return Path(result.stored_path).read_bytes()


def test_crlf_output_is_saved_as_crlf_not_cr_cr_lf(tmp_path: Path) -> None:
    output = "line one\r\nline two\r\nline three\r\n"
    assert _saved(tmp_path, output) == output.encode("utf-8")


def test_lf_output_is_saved_as_lf(tmp_path: Path) -> None:
    output = "line one\nline two\n"
    assert _saved(tmp_path, output) == output.encode("utf-8")


def test_a_lone_cr_progress_line_survives(tmp_path: Path) -> None:
    output = "10%\r20%\r30%\rdone\n"
    assert _saved(tmp_path, output) == output.encode("utf-8")


def test_non_ascii_output_round_trips(tmp_path: Path) -> None:
    output = "转换完成\r\n结果成功\r\n"
    assert _saved(tmp_path, output) == output.encode("utf-8")
