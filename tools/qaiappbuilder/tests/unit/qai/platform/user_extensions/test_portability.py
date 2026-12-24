# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""ModelBuilder's import rules checked at install time, and dependency install."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from qai.platform.user_extensions import dependencies
from qai.platform.user_extensions.portability import portability_errors


def _package(root: Path, files: dict[str, str | bytes]) -> SimpleNamespace:
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
    return SimpleNamespace(root=root, python_package="qai_ext_demo")


_INIT = "python/qai_ext_demo/__init__.py"
_GOOD = "def wire_into_chat(ctx, services):\n    return ()\n"


def test_a_good_package_passes(tmp_path: Path) -> None:
    skill = "---\nname: demo\ndescription: d\n---\nbody\n"
    package = _package(tmp_path, {_INIT: _GOOD, "skills/demo/SKILL.md": skill})
    assert portability_errors(package) == []


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({_INIT: "async def wire_into_chat(ctx, services):\n    return ()\n"}, "wire_into_chat"),
        ({_INIT: "def wire_into_chat(ctx):\n    return ()\n"}, "wire_into_chat"),
        ({_INIT: "x = 1\n"}, "define a hook"),
        ({_INIT: _GOOD, "config.toml": ""}, "reserved"),
        ({_INIT: _GOOD, "a.md": b"\xef\xbb\xbfx"}, "BOM"),
        ({_INIT: _GOOD, "frontend/a.ts": ""}, "compiling"),
        ({_INIT: _GOOD, "skills/demo/SKILL.md": "no front matter"}, "front matter"),
    ],
)
def test_what_modelbuilder_refuses(tmp_path: Path, files: dict, message: str) -> None:
    assert any(message in e for e in portability_errors(_package(tmp_path, files)))


def test_install_requirements_runs_pip_in_this_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(dependencies.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        dependencies.subprocess,
        "run",
        lambda cmd, **_kw: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    dependencies.install_requirements(["psutil>=5"])
    assert seen[0][1:4] == ["-m", "pip", "install"] and seen[0][-1] == "psutil>=5"


@pytest.mark.parametrize("bad", ["--index-url=x", "pkg @ https://example.invalid/p.whl", "../dir"])
def test_install_requirements_refuses_options_urls_and_paths(bad: str) -> None:
    with pytest.raises(dependencies.DependencyError):
        dependencies.install_requirements([bad])
