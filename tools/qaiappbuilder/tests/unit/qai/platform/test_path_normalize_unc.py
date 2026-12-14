# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``is_unc_network_path`` — pure-string UNC classification (no I/O)."""

from __future__ import annotations

import pytest

from qai.platform.path_normalize import is_unc_network_path


@pytest.mark.parametrize(
    "raw",
    [
        r"\\srv\share",
        r"\\srv\share\a\b.txt",
        "//srv/share/a",
        r"\\localhost\C$\Windows",
        r"\\127.0.0.1\c$",
        r"\\?\UNC\srv\share\a",
        r"\\?\unc\srv\share",
        "//?/UNC/srv/share",
        "  \\\\srv\\share  ",
    ],
)
def test_network_paths_are_unc(raw: str) -> None:
    assert is_unc_network_path(raw) is True


@pytest.mark.parametrize(
    "raw",
    [
        "",
        r"\\",
        r"C:\Users\a.txt",
        "c:/users/a.txt",
        r"Z:\mapped\share\file",
        r"\\?\C:\t\a",
        r"\\?\Volume{1234}\x",
        r"\\.\pipe\x",
        r"\\.\C:\t",
        r"relative\path",
        r"\single\leading",
        "/usr/lib",
    ],
)
def test_local_paths_are_not_unc(raw: str) -> None:
    assert is_unc_network_path(raw) is False


def test_non_string_is_not_unc() -> None:
    assert is_unc_network_path(None) is False  # type: ignore[arg-type]
