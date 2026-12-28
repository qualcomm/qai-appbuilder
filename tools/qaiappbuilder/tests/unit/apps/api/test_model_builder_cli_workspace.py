# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The workspace-init command creates models under the configured directory."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.build.model_builder_cli import workspace_init_main


def _settings(tmp_path: Path, root: str) -> Path:
    config = tmp_path / "data" / "config" / "forge_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"workspace": {"model_root": root}}), encoding="utf-8")
    return tmp_path / "data"


def test_uses_the_working_directory_from_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QAI_DATA__DATA_DIR", str(_settings(tmp_path, str(tmp_path / "models"))))

    assert workspace_init_main(["demo"]) == 0

    assert (tmp_path / "models" / "demo" / "plan.md").is_file()


def test_explicit_root_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QAI_DATA__DATA_DIR", str(_settings(tmp_path, str(tmp_path / "models"))))

    assert workspace_init_main(["demo", "--wos-ai-root", str(tmp_path / "session")]) == 0

    assert (tmp_path / "session" / "demo" / "plan.md").is_file()
    assert not (tmp_path / "models").exists()
