# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The check made before a working directory is saved."""

from __future__ import annotations

from pathlib import Path

import pytest

from qai.platform.folder_dialog import clean_folder_path, folder_problem


def test_usable_folder(tmp_path: Path) -> None:
    assert folder_problem(str(tmp_path)) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("name", "problem"),
    [("missing", "not_found"), ("file.txt", "not_directory")],
)
def test_unusable_path(tmp_path: Path, name: str, problem: str) -> None:
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    assert folder_problem(str(tmp_path / name)) == problem


def test_relative_path_is_refused() -> None:
    assert folder_problem("my-project") == "not_absolute"


def test_copy_as_path_quotes_are_removed() -> None:
    assert clean_folder_path('  "C:\\my project" ') == "C:\\my project"
    assert clean_folder_path("   ") == ""
