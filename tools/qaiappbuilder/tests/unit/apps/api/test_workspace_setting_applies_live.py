# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A changed working directory applies without restarting the backend."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.api._chat_feature_skill_provider import FeatureSkillProvider
from apps.api._workspace_resolver import resolve_workspace_root
from interfaces.http.routes.user_prefs import mirror_workspace_setting
from qai.chat.adapters.system_prompt_builder import RichSystemPromptBuilder
from qai.model_builder.adapters.workspace_initializer import (
    FileSystemWorkspaceInitializer,
)


def _container(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        data_paths=SimpleNamespace(root=tmp_path),
        settings=SimpleNamespace(workspace=SimpleNamespace(model_root="")),
    )


def test_saved_workspace_reaches_the_resolver_and_keeps_other_keys(tmp_path: Path) -> None:
    config = tmp_path / "config" / "forge_config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"genie_service": {"port": 1}}), encoding="utf-8")
    container = _container(tmp_path)

    mirror_workspace_setting(container, {"workspace": {"model_root": "D:/models"}, "ui": {}})

    assert resolve_workspace_root(container) == "D:/models"
    saved = json.loads(config.read_text(encoding="utf-8"))
    assert saved["genie_service"] == {"port": 1}
    assert "ui" not in saved


def test_unreadable_config_file_is_left_alone(tmp_path: Path) -> None:
    config = tmp_path / "config" / "forge_config.json"
    config.parent.mkdir()
    config.write_text("{not json", encoding="utf-8")

    mirror_workspace_setting(_container(tmp_path), {"workspace": {"model_root": "D:/m"}})

    assert config.read_text(encoding="utf-8") == "{not json"


def test_skill_text_follows_the_current_and_the_conversation_workspace(tmp_path: Path) -> None:
    skill = tmp_path / "model-builder" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("work in ${WORKSPACE}", encoding="utf-8")
    current = {"root": "C:/first"}
    provider = FeatureSkillProvider(
        features_dir=tmp_path,
        workspace_root=lambda: current["root"],
        tool_mode_dir_map={"model-build": "model-builder"},
    )

    assert provider("model-build") == "work in C:/first"
    current["root"] = "D:/second"
    assert provider("model-build") == "work in D:/second"
    assert provider("model-build", workspace_root="E:/session") == "work in E:/session"


def test_prompt_builder_reads_the_root_per_request() -> None:
    current = {"root": "C:/first"}
    builder = RichSystemPromptBuilder(workspace_root_provider=lambda: current["root"])

    assert builder._effective_workspace_root({}) == "C:/first"
    current["root"] = "D:/second"
    assert builder._effective_workspace_root({}) == "D:/second"
    assert builder._effective_workspace_root({"_session_workspace_root": "E:/s"}) == "E:/s"


@pytest.mark.asyncio
async def test_model_workspace_follows_a_changed_root(tmp_path: Path) -> None:
    current = {"root": tmp_path / "first"}
    initializer = FileSystemWorkspaceInitializer(wos_ai_root=lambda: current["root"])
    current["root"] = tmp_path / "second"

    await initializer.init(workdir=tmp_path / "second" / "model", model_name="model")

    assert (tmp_path / "second" / "model" / "plan.md").is_file()
    with pytest.raises(ValueError, match="workdir must be under"):
        await initializer.init(workdir=tmp_path / "first" / "model", model_name="model")
