# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""FileGuard: bundled programs run without ASK wherever the app is installed.

The default install (%LOCALAPPDATA%\\QAIAppbuilder) sits under %USERPROFILE%, whose rwx entry in
factory/config/file_guard_paths.json covers the whole install tree. Installed elsewhere
(D:\\Program Files\\QAIAppbuilder) the root is only read-only, so launching Playwright's Chromium or
ast-grep fell through to an ASK nobody answers and the tools hung. The resolver now adds READ+EXECUTE
(never WRITE) for the install tree's bundled-executable folders. Same union rule as check_permission.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

import apps.api._workspace_resolver as wr

ROOT = Path(__file__).resolve().parents[4]
R, W, X, D = 1, 2, 4, 8

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")


def decide(rows, path: str, want: int) -> str:
    from qai.security.application.use_cases.check_permission import _path_under_any_prefix

    allow = deny = 0
    for prefix, a, d in rows:
        if _path_under_any_prefix(path, (prefix,)):
            allow |= a
            deny |= d
    if want & deny:
        return "DENY"
    return "ALLOW" if (want & allow) == want else "ASK"


@pytest.fixture
def install_root(tmp_path: Path) -> Path:
    """An install tree outside %USERPROFILE% semantics: a path with a space and the real config."""
    root = tmp_path / "Program Files" / "QAIAppbuilder" / "app"
    (root / "factory" / "config").mkdir(parents=True)
    shutil.copy(ROOT / "factory" / "config" / "file_guard_paths.json", root / "factory" / "config")
    return root


@pytest.fixture
def rows(install_root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(wr, "_repo_root", lambda c: install_root)
    # Drop the %USERPROFILE% grant so tmp_path (which lives under it) behaves like D:\.
    monkeypatch.delenv("USERPROFILE", raising=False)
    return wr.resolve_file_guard_masked_paths(None)


@pytest.mark.parametrize(
    "rel",
    [
        r"envs\ms-playwright\chromium-1228\chrome-win\chrome.exe",
        r"envs\ms-playwright\chromium_headless_shell-1228\chrome-win\headless_shell.exe",
        r"vendor\bin\x64\ast-grep.exe",
        r"vendor\bin\arm64\guard-injector.exe",
    ],
)
def test_bundled_programs_can_run_but_not_be_written(rows, install_root: Path, rel: str) -> None:
    exe = str(install_root / rel)
    assert decide(rows, exe, R | X) == "ALLOW"
    assert decide(rows, exe, W) == "ASK"
    assert decide(rows, exe, D) == "ASK"


@pytest.mark.parametrize("rel", [r"src\qai\__init__.py", r"envs\.venv_x64_313\x.py", r"vendor\binx\a.exe"])
def test_rest_of_the_tree_is_not_widened(rows, install_root: Path, rel: str) -> None:
    assert decide(rows, str(install_root / rel), X) == "ASK"


def test_entries_carry_no_write_bit(rows, install_root: Path) -> None:
    mine = {str(install_root / "envs" / "ms-playwright").casefold(), str(install_root / "vendor" / "bin").casefold()}
    hits = [r for r in rows if r[0].casefold() in mine]
    assert len(hits) == 2
    for _path, allow, deny in hits:
        assert allow == R | X
        assert deny == 0


def test_missing_config_still_yields_the_bundled_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wr, "_repo_root", lambda c: tmp_path)
    paths = {r[0].casefold() for r in wr.resolve_file_guard_masked_paths(None)}
    assert str(tmp_path / "vendor" / "bin").casefold() in paths


def test_no_root_yields_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wr, "_repo_root", lambda c: None)
    assert wr.resolve_file_guard_masked_paths(None) == ()
