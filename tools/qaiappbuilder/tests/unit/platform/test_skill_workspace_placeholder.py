# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A SKILL.md loaded on demand names the request's working directory."""

from __future__ import annotations

from qai.platform.skills.placeholders import (
    expand_skill_placeholders,
    reset_skill_workspace,
    set_skill_workspace,
)

BODY = "write under ${WORKSPACE}/model"


def test_workspace_is_expanded_while_bound() -> None:
    token = set_skill_workspace("D:/models")
    try:
        assert expand_skill_placeholders(BODY) == "write under D:/models/model"
    finally:
        reset_skill_workspace(token)

    assert expand_skill_placeholders(BODY) == BODY
