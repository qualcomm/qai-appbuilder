# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

import pytest

from qai.ai_coding.infrastructure.tools.handlers.exec_diagnostics import (
    format_exit_diagnostics,
    is_benign_nonzero_exit,
)
from qai.platform.logging.exec_log import classify_outcome


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("grep foo file.txt", 1),
        ("rg -n foo src", 1),
        ("findstr /s foo *.py", 1),
        ('& "C:\\tools\\rg.exe" foo', 1),
        ("C:\\x\\grep.exe -r foo .", 1),
        ("git grep foo", 1),
        ("git diff --exit-code", 1),
        ("git diff --quiet HEAD", 1),
        ("fc a.txt b.txt", 1),
        ("where nosuchtool", 1),
        ("robocopy src dst /E", 1),
        ("robocopy src dst /E", 7),
    ],
)
def test_benign(command: str, code: int) -> None:
    assert is_benign_nonzero_exit(command, code)


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("grep foo file.txt", 2),  # real error: missing file / bad regex
        ("rg foo", 2),
        ("robocopy src dst", 8),
        ("git diff", 1),  # plain git diff exits 0 or fails; 1 is an error
        ("git status", 1),
        ("git diff --check", 2),
        ("grep foo f | wc -l", 1),  # pipeline: code belongs to the last part
        ("grep foo f && echo hi", 1),
        ("grep foo f > out.txt", 1),
        ("python run.py", 1),
        ("pytest -q", 1),
        ("", 1),
        ("grep foo file.txt", 0),
        ("grep foo file.txt", None),
    ],
)
def test_not_benign(command: str, code) -> None:
    assert is_benign_nonzero_exit(command, code) == ""


def test_diagnostic_says_not_an_error_and_keeps_other_hints() -> None:
    diag = format_exit_diagnostics(1, "", "", command="grep foo x.txt")
    assert "no matches" in diag and "do not retry" in diag
    # a real failure is untouched
    real = format_exit_diagnostics(2, "", "Access is denied.", command="grep foo x")
    assert "no matches" not in real


def test_classify_outcome_benign() -> None:
    assert classify_outcome(exit_code=1, benign=True) == "ok"
    assert classify_outcome(exit_code=1) == "failed"
    assert classify_outcome(exit_code=1, benign=True, timed_out=True) == "timeout"
