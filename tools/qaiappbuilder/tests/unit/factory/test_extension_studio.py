# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Extension Studio: every template must stay installable, and nothing installs by itself."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from qai.platform.user_extensions.manifest import load_manifest
from qai.platform.user_extensions.package_check import check_package

_STUDIO = Path(__file__).resolve().parents[3] / "factory" / "extensions" / "extension-studio"
sys.path.insert(0, str(_STUDIO / "python"))

from qai_ext_extension_studio import drafts  # noqa: E402


@pytest.fixture
def store(tmp_path: Path) -> drafts.Drafts:
    return drafts.Drafts(tmp_path, _STUDIO)


def test_studio_manifest_is_sandboxed() -> None:
    manifest = load_manifest(_STUDIO)
    assert manifest.sandbox is True
    # without it the install window and the toolbar silently do not exist
    assert manifest.frontend == "frontend/index.js"
    check_package(manifest)


@pytest.mark.parametrize("template", drafts.TEMPLATES)
def test_template_passes_every_install_check(
    store: drafts.Drafts, tmp_path: Path, template: str
) -> None:
    store.run("new", "word-counter", title='Word "Counter"', template=template)
    summary = store.stage("word-counter", keep=False)
    assert summary["name"] == "word-counter"
    assert summary["warnings"] == []
    for source in summary["sources"]:
        assert "tpl" not in source["path"] + (source["text"] or "").lower()
        # the templates' licence header must not end up in the user's extension
        assert "Copyright" not in (source["text"] or "")
    assert not (tmp_path / "extension" / "installed" / "word-counter").exists()


def test_request_install_stages_and_installs_nothing(store: drafts.Drafts, tmp_path: Path) -> None:
    store.run("new", "word-counter", template="tool")
    result = store.run("request_install", "word-counter")
    assert "\ninstall_request: word-counter@" in result
    assert "token" not in result
    installed = tmp_path / "extension" / "installed"
    assert list(installed.rglob("extension.json")) == []


def test_check_reports_a_python_syntax_error(store: drafts.Drafts, tmp_path: Path) -> None:
    store.run("new", "word-counter", template="tool")
    init = tmp_path / "extension/drafts/word-counter/python/qai_ext_word_counter/__init__.py"
    init.write_text(init.read_text(encoding="utf-8") + "def broken(:\n", encoding="utf-8")
    with pytest.raises(drafts.DraftError):
        store.run("check", "word-counter")


@pytest.mark.parametrize("name", ["../x", "Bad", "extension-studio", "system-info", ""])
def test_bad_or_builtin_names_are_refused(store: drafts.Drafts, name: str) -> None:
    with pytest.raises(drafts.DraftError):
        store.run("new", name, template="tool")


def test_status_and_open(store: drafts.Drafts, tmp_path: Path) -> None:
    assert "No install" in store.run("status", "word-counter")
    store.record("word-counter", {"installed": False, "error": "boom"})
    assert "boom" in store.run("status", "word-counter")
    with pytest.raises(drafts.DraftError):
        store.run("open", "word-counter")


def test_update_keeps_the_previous_version_and_export_refuses_secrets(
    store: drafts.Drafts, tmp_path: Path
) -> None:
    installed = tmp_path / "extension" / "installed" / "word-counter"
    store.run("new", "word-counter", template="tool")
    shutil.copytree(tmp_path / "extension" / "drafts" / "word-counter", installed)
    store.run("request_install", "word-counter")
    staged = store.stage("word-counter")
    assert staged["replaces"] is True
    store.run("restore", "word-counter")
    assert store.export("word-counter")[:2] == b"PK"
    (installed / "notes.md").write_text('password = "hunter2hunter2"', encoding="utf-8")
    with pytest.raises(drafts.DraftError):
        store.export("word-counter")


def test_required_packages_are_shown_before_install(
    store: drafts.Drafts, tmp_path: Path
) -> None:
    store.run("new", "word-counter", template="tool")
    path = tmp_path / "extension" / "drafts" / "word-counter" / "extension.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["requires"] = {"python": ["qai-studio-absent>=1"]}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert store.stage("word-counter", keep=False)["requires_python"] == ["qai-studio-absent>=1"]
    assert "qai-studio-absent" in store.run("check", "word-counter")
