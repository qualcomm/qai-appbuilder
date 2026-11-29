# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""scripts/setup/precompile_pyc.py: compiles into PYTHONPYCACHEPREFIX, reports progress, never fails on a bad file."""

from __future__ import annotations

import importlib.util
import io
import re
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "setup" / "precompile_pyc.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("precompile_pyc_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


def test_compiles_into_the_prefix_with_progress(mod, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src"
    (src / "pkg" / "__pycache__").mkdir(parents=True)
    for i in range(30):
        (src / "pkg" / f"m{i}.py").write_text(f"X = {i}\n", encoding="utf-8")
    (src / "pkg" / "broken.py").write_text("def (:\n", encoding="utf-8")
    (src / "pkg" / "__pycache__" / "ignored.py").write_text("X = 1\n", encoding="utf-8")
    prefix = tmp_path / "pycache"
    monkeypatch.setattr(sys, "pycache_prefix", str(prefix))  # what PYTHONPYCACHEPREFIX sets, in-process
    monkeypatch.setattr(mod, "CHUNK", 4)
    out = io.StringIO()

    ok, bad = mod.run([src], workers=1, out=out)

    assert (ok, bad) == (30, 1)
    assert len(list(prefix.rglob("*.pyc"))) == 30
    assert not list(src.rglob("*.pyc"))  # nothing next to the sources
    lines = out.getvalue().splitlines()
    progress = [ln for ln in lines if ln.startswith("[PYC] ")]
    assert progress[0] == "[PYC] 0/31 files (0%)" and progress[-1] == "[PYC] 31/31 files (100%)"
    assert all(re.fullmatch(r"\[PYC\] \d+/31 files \(\d+%\)", ln) for ln in progress)
    assert lines[-1].startswith("[OK]   pre-compiled 30 files in ") and lines[-1].endswith("(1 skipped)")


def test_empty_and_missing_folders_do_not_fail(mod, tmp_path: Path, capsys) -> None:
    assert mod.main([str(tmp_path / "nope")]) == 0
    assert "not a folder" in capsys.readouterr().out
    assert mod.run([tmp_path], workers=1, out=io.StringIO()) == (0, 0)
