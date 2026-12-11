# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The ``exec`` tool description gains a Git-Bash hint only when bash exists."""

from __future__ import annotations

import copy

from qai.chat.application.use_cases.streaming import _apply_git_bash_exec_hint
from qai.platform.process import git_shell

_SCHEMAS = [
    {"type": "function", "function": {"name": "read", "description": "R"}},
    {"type": "function", "function": {"name": "exec", "description": "E"}},
]


def test_no_git_bash_leaves_schemas_untouched(monkeypatch):
    monkeypatch.setattr(git_shell, "git_bash_available", lambda: False)
    before = copy.deepcopy(_SCHEMAS)
    out = _apply_git_bash_exec_hint(_SCHEMAS)
    assert out is _SCHEMAS
    assert _SCHEMAS == before


def test_git_bash_appends_hint_to_exec_only(monkeypatch):
    monkeypatch.setattr(git_shell, "git_bash_available", lambda: True)
    before = copy.deepcopy(_SCHEMAS)
    out = _apply_git_bash_exec_hint(_SCHEMAS)
    by_name = {s["function"]["name"]: s["function"]["description"] for s in out}
    assert by_name["read"] == "R"
    assert by_name["exec"].startswith("E\n\n")
    assert git_shell.GIT_BASH_HINT in by_name["exec"]
    assert "prefer shell='sh'" in by_name["exec"]
    assert "<(...)" in by_name["exec"]
    # The shared registry input is never mutated.
    assert _SCHEMAS == before
