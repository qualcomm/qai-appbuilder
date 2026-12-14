# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``skill.policy.json`` keys starting with "_" are comments, not unknown keys."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from qai.security.infrastructure.skill_capability_loader import load_skill_policy_file


def _write(tmp_path: Path, extra: dict) -> Path:
    p = tmp_path / "skill.policy.json"
    p.write_text(json.dumps({"version": 1, **extra}), encoding="utf-8")
    return p


def test_underscore_keys_do_not_warn(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = _write(tmp_path, {"_comment": "note", "_why": "x"})
    with caplog.at_level(logging.WARNING):
        cap = load_skill_policy_file(path, {}, skill_name="demo")
    assert cap is not None
    assert "unknown key" not in caplog.text


def test_real_unknown_key_still_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = _write(tmp_path, {"bogus": 1})
    with caplog.at_level(logging.WARNING):
        cap = load_skill_policy_file(path, {}, skill_name="demo")
    assert cap is not None
    assert "unknown key 'bogus'" in caplog.text
