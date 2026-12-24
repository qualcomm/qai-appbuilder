# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Installing from a zip archive or a folder: stage (validate, run nothing) -> commit."""

from __future__ import annotations

import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from qai.platform.user_extensions import ExtensionInstaller, InstallError, discover_extension_dirs

from .conftest import manifest, tool_decl

pytestmark = pytest.mark.unit

_MANIFEST = manifest(
    "demo-ext",
    frontend="frontend/index.js",
    contributes={"tools": [tool_decl("demo_echo", "command")]},
    x_appbuilder={"mcp_servers": [{"name": "srv", "command": "x"}]},
)
_CODE = (
    "raise RuntimeError('must never run while staging')\n"
    "def wire_into_chat(ctx, services):\n"
    "    return ()\n"
)


def _zip(files: dict[str, str | bytes], *, links: tuple[str, ...] = ()) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
    buf.seek(0)
    return buf


def _ext_files(prefix: str = "", data=_MANIFEST, **more: str) -> dict[str, str]:
    files = {
        f"{prefix}extension.json": json.dumps(data),
        f"{prefix}python/qai_ext_demo_ext/__init__.py": _CODE,
        f"{prefix}frontend/index.js": "export function activate(api) {}\n",
        f"{prefix}skills/demo-skill/SKILL.md": "---\nname: demo-skill\ndescription: d\n---\n",
    }
    files.update({prefix + k: v for k, v in more.items()})
    return files


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "extensions"
    r.mkdir()
    return r


@pytest.mark.parametrize("prefix", ["", "demo-ext/", "anything-1.2/"])
def test_stage_zip_summary_and_commit(root: Path, prefix: str) -> None:
    installer = ExtensionInstaller(root)
    staged = installer.stage_zip(_zip(_ext_files(prefix)))
    s = staged.summary()
    assert (s["name"], s["version"], s["runs_code"], s["runs_frontend_code"], s["replaces"]) == (
        "demo-ext",
        "1.0.0",
        True,
        True,
        False,
    )
    assert s["tools"] == [{"name": "demo_echo", "group": "command", "result_category": "query"}]
    assert s["skills"] == ["demo-skill"] and s["mcp_servers"][0]["name"] == "demo-ext-srv"
    assert discover_extension_dirs(root) == []  # staging is hidden from the scan
    installer.commit(staged.token)
    assert [p.name for p in discover_extension_dirs(root)] == ["demo-ext"]


@pytest.mark.parametrize(
    ("files", "code"),
    [
        (_ext_files(**{"python/stray.py": ""}), "extensions.invalid_package"),
        (_ext_files(**{"frontend/index.js": "eval('1')"}), "extensions.invalid_package"),
        (_ext_files(**{"frontend/index.js": "import 'vue';"}), "extensions.invalid_package"),
        (_ext_files(data={**_MANIFEST, "manifest_version": 1}), "extensions.invalid_manifest"),
        ({"extension.json": json.dumps(manifest("demo-ext"))}, "extensions.invalid_package"),
    ],
)
def test_stage_rejects(root: Path, files: dict[str, str], code: str) -> None:
    with pytest.raises(InstallError) as info:
        ExtensionInstaller(root).stage_zip(_zip(files))
    assert info.value.code == code
    assert not any((root / ".staging").glob("*/raw")) if (root / ".staging").exists() else True


@pytest.mark.parametrize("bad", ["../evil.txt", "/abs.txt", "C:/x.txt"])
def test_unsafe_paths(root: Path, bad: str) -> None:
    with pytest.raises(InstallError):
        ExtensionInstaller(root).stage_zip(_zip({**_ext_files(), bad: "x"}))


def test_symlink_refused(root: Path) -> None:
    with pytest.raises(InstallError):
        ExtensionInstaller(root).stage_zip(_zip(_ext_files(), links=("link",)))


def test_commit_requires_replace(root: Path) -> None:
    installer = ExtensionInstaller(root)
    installer.commit(installer.stage_zip(_zip(_ext_files())).token)
    staged = installer.stage_zip(_zip(_ext_files()))
    assert staged.summary()["replaces"] and staged.installed_version == "1.0.0"
    with pytest.raises(InstallError) as info:
        installer.commit(staged.token)
    assert info.value.code == "extensions.exists"
    installer.commit(staged.token, replace=True)


def test_stage_folder(root: Path, tmp_path: Path) -> None:
    src = tmp_path / "src" / "demo-ext"
    for rel, content in _ext_files().items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    staged = ExtensionInstaller(root).stage_folder(src)
    assert staged.manifest.name == "demo-ext"
