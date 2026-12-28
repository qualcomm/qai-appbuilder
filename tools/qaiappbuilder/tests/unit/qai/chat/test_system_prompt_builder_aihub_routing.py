# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""AI Hub intent routing: cloud jobs stay in the default chat, where the Model Center serves them."""

from __future__ import annotations

import pytest

from qai.chat.adapters.system_prompt_builder import (
    RichSystemPromptBuilder,
    _auto_detect_tool_mode,
)
from qai.chat.application.ports import SystemPromptRequest

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "message",
    [
        "compile my model on AI Hub",
        "profile my model via AI Hub",
        "compile an AI Hub model",
        "profile this AI Hub model",
        "upload my model to Qualcomm AI Hub",
        "show me the AI Hub device list",
        "compile for Snapdragon 8 Gen 3",
        "run cloud profiling of MobileNet without physical hardware",
        "请在 AI Hub 云端编译这个模型",
    ],
)
def test_cloud_jobs_select_no_mode(message: str) -> None:
    assert _auto_detect_tool_mode(message) is None


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("download ResNet50 from AI Hub", "model-hub"),
        ("从 Qualcomm AI-Hub 下载 inception", "model-hub"),
        ("run the melotts voice_ai package", "model-hub"),
        ("I have the device, compile locally", "model_build"),
        ("I own the hardware; compile my model on AI Hub", "model_build"),
        ("compile an AI Hub model locally", "model_build"),
        ("compile my ONNX model. What is AI Hub?", None),
        ("convert my ONNX model to QNN", "model_build"),
        ("AI Hub 的 yolo 模型怎么量化", None),
    ],
)
def test_neighboring_workflows_keep_their_routes(message: str, expected: str | None) -> None:
    assert _auto_detect_tool_mode(message) == expected


def test_explicit_app_builder_mode_is_not_overridden_by_aihub_words() -> None:
    builder = RichSystemPromptBuilder(feature_skill_provider=lambda _: "# App Builder")
    result = builder.build(
        SystemPromptRequest(
            tool_mode="app-builder",
            extra={"latest_user_message": "build an app that uses an AI Hub model"},
        )
    )

    assert result.effective_tool_mode == "app-builder"


def test_cloud_profile_precedes_overlapping_model_hub_download() -> None:
    message = "download resnet50 from AI Hub and profile it on AI Hub"
    assert _auto_detect_tool_mode(message) is None


def test_cloud_job_keeps_the_default_prompt() -> None:
    builder = RichSystemPromptBuilder(feature_skill_provider=lambda _: "# feature skill")
    result = builder.build(SystemPromptRequest(extra={"latest_user_message": "Profile my model on AI Hub"}))

    assert not result.effective_tool_mode
    assert not result.skill_body
