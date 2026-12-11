# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The ``exec`` tool description gains a Git-Bash hint only for cloud models on a
machine that has Git Bash, on every path that advertises tools."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from qai.platform.process import git_shell

_SCHEMAS = [
    {"type": "function", "function": {"name": "read", "description": "R"}},
    {"type": "function", "function": {"name": "exec", "description": "E"}},
]


def _exec_desc(schemas):
    return next(s["function"]["description"] for s in schemas if s["function"]["name"] == "exec")


def test_no_git_bash_leaves_schemas_untouched(monkeypatch):
    monkeypatch.setattr(git_shell, "git_bash_available", lambda: False)
    before = copy.deepcopy(_SCHEMAS)
    out = git_shell.apply_exec_hint(_SCHEMAS)
    assert out is _SCHEMAS
    assert _SCHEMAS == before


def test_git_bash_appends_hint_to_exec_only(monkeypatch):
    monkeypatch.setattr(git_shell, "git_bash_available", lambda: True)
    before = copy.deepcopy(_SCHEMAS)
    out = git_shell.apply_exec_hint(_SCHEMAS)
    by_name = {s["function"]["name"]: s["function"]["description"] for s in out}
    assert by_name["read"] == "R"
    assert by_name["exec"].startswith("E\n\n")
    assert git_shell.GIT_BASH_HINT in by_name["exec"]
    assert "prefer shell='sh'" in by_name["exec"]
    assert "<(...)" in by_name["exec"]
    # The shared registry input is never mutated.
    assert _SCHEMAS == before


def test_local_model_never_gets_the_hint(monkeypatch):
    monkeypatch.setattr(git_shell, "git_bash_available", lambda: True)
    out = git_shell.apply_exec_hint(_SCHEMAS, is_local=True)
    assert out is _SCHEMAS
    assert _exec_desc(out) == "E"


def test_non_windows_never_adds_hint(monkeypatch):
    monkeypatch.setattr(git_shell.sys, "platform", "linux")
    git_shell.clear_cache()
    assert git_shell.exec_tool_hint() == ""
    assert git_shell.apply_exec_hint(_SCHEMAS) is _SCHEMAS


# --- real call sites ---------------------------------------------------------------------


@pytest.fixture
def _bash(monkeypatch):
    monkeypatch.setattr(git_shell, "git_bash_available", lambda: True)


def test_main_turn_hint_is_cloud_only(_bash):
    """streaming._collect_tool_schemas applies the hint after the cloud overrides."""
    import inspect

    from qai.chat.application.use_cases import streaming

    src = inspect.getsource(streaming.StreamChatUseCase._collect_tool_schemas)
    assert "apply_exec_hint(base, is_local=is_local)" in src


def test_sub_agent_advertised_exec_gets_hint_only_for_cloud(_bash):
    """Drive the real ``_sub_agent_tool_schemas`` composer, then the same call the
    sub-agent run makes on its result (``agent_tool`` ~L1925)."""
    from qai.chat.adapters import agent_tool

    class _Executor:
        def schemas(self):
            return tuple(copy.deepcopy(_SCHEMAS))

    for hint, cloud in (("local::qwen", False), ("claude-x", True)):
        tools = agent_tool._sub_agent_tool_schemas(
            _Executor(), is_local=agent_tool._is_local_model_hint(hint)
        )
        out = git_shell.apply_exec_hint(
            tools, is_local=agent_tool._is_local_model_hint(hint)
        )
        assert (git_shell.GIT_BASH_HINT in _exec_desc(out)) is cloud, hint


def test_discussion_speaker_hint_follows_the_speaker_model(_bash):
    """The speaker's model decides, so the hint is applied where it is known."""
    from qai.chat.application.use_cases import orchestrate_discussion as od

    for hint, cloud in (("local::qwen", False), ("claude-x", True)):
        out = git_shell.apply_exec_hint(
            copy.deepcopy(_SCHEMAS), is_local=od._is_local_model_hint(hint)
        )
        assert (git_shell.GIT_BASH_HINT in _exec_desc(out)) is cloud, hint
