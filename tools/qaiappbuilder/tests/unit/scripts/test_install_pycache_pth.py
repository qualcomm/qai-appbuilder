# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""scripts/setup/install_pycache_pth.py: the .pth must be pure ASCII and still carry the exact path.

Python 3.10's site.py decodes .pth files with the locale code page; UTF-8 bytes from a non-ASCII user name in the
install path made the interpreter die at start-up (.venv_x64_310 is created on EXE installs too, by the in-app
builder-environment installer).
"""

from __future__ import annotations

import importlib.util
import os
import site
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "setup" / "install_pycache_pth.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("install_pycache_pth_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize(
    "root",
    [
        "C:/Users/张三/AppData/Local/QAIAppbuilder/app",
        "D:/Program Files/QAIAppbuilder/app",
        "C:/Users/O'Brien/AppData/Local/QAIAppbuilder/app",  # a quote no longer breaks the program
    ],
)
def test_pth_is_ascii_and_sets_the_prefix(
    mod, root: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = mod._pth_content(Path(root))
    text.encode("ascii")  # raises if any non-ASCII byte is left
    assert text.count("\n") == 1 and text.startswith("import ")

    # Execute the line exactly like site.py does and check the resulting prefix.
    monkeypatch.delenv("QAI_REPO_ROOT", raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    before = sys.pycache_prefix
    try:
        (tmp_path / "pycache.pth").write_bytes(text.encode("ascii"))
        site.addpackage(str(tmp_path), "pycache.pth", set())
        assert sys.pycache_prefix == os.path.join(Path(root).as_posix(), "data", "caches", "pycache")
    finally:
        sys.pycache_prefix = before


def test_locale_decoding_cannot_fail(mod) -> None:
    """What Python 3.10 does: decode with a non-UTF-8 code page (cp936 / cp1252) - must round-trip."""
    text = mod._pth_content(Path("C:/Users/张三/QAIAppbuilder/app"))
    raw = text.encode("utf-8")
    for cp in ("cp936", "cp1252"):
        assert raw.decode(cp) == text
