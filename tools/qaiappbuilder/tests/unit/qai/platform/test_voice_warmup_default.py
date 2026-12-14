# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Voice warm-up is opt-in: it can download weights / time out at startup."""

from __future__ import annotations

from qai.platform.config.settings import Settings


def test_voice_warmup_off_by_default() -> None:
    assert Settings().app_builder.voice_warmup_enabled is False


def test_voice_warmup_can_be_enabled_by_env(monkeypatch) -> None:
    monkeypatch.setenv("QAI_APP_BUILDER__VOICE_WARMUP_ENABLED", "true")
    assert Settings().app_builder.voice_warmup_enabled is True
