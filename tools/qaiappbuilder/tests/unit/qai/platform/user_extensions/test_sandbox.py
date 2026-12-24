# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""An extension that is only usable while the user has selected it."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

from apps.api._user_extensions_di import prompt_addenda_for, sandbox_blocked_for
from qai.chat.application.use_cases.orchestrate_discussion import (
    OrchestrateDiscussionUseCase,
)
from qai.chat.application.use_cases.streaming import StreamChatUseCase, _call_disabled
from qai.platform.user_extensions.state import ExtensionStateStore

NONE: frozenset[str] = frozenset()
SELECTED = frozenset({"demo-ext"})


def test_manifest_default_and_user_choice(make_ext, make_host, tmp_path) -> None:
    make_ext(x_appbuilder={"sandbox": True, "prompts": [{"when": "always", "text": "A"}]})
    state = ExtensionStateStore(tmp_path / "state.json")
    host = make_host(sandbox_choice=state.sandbox)
    (status,) = host.load_all()
    assert status.sandbox
    # no ui / frontend, but it must be selectable
    assert [e["name"] for e in host.ui_entries()] == ["demo-ext"]
    container = SimpleNamespace(user_extensions=SimpleNamespace(host=host))
    assert prompt_addenda_for(container, NONE).system_suffix == ""
    assert "A" not in prompt_addenda_for(container, NONE).context
    assert "A" in prompt_addenda_for(container, SELECTED).context

    state.set_sandbox("demo-ext", False)
    assert not host.refresh_sandbox("demo-ext").sandbox
    assert "A" in prompt_addenda_for(container, NONE).system_suffix
    state.forget("demo-ext")
    assert host.refresh_sandbox("demo-ext").sandbox


def test_blocked_names_cover_tools_skills_and_mcp() -> None:
    def hidden(selected):
        if "demo-ext" in selected:
            return NONE, NONE, NONE
        return frozenset({"demo_echo"}), frozenset({"s1"}), frozenset({"demo-ext-srv"})

    container = SimpleNamespace(
        user_extensions=SimpleNamespace(host=SimpleNamespace(sandbox_hidden=hidden))
    )
    names = ["demo-ext-srv__find", "mcp__demo-ext-srv__list_resources", "other__find", "read"]
    tools = SimpleNamespace(schemas=lambda: [{"function": {"name": n}} for n in names])
    blocked = sandbox_blocked_for(container, tools, NONE)
    assert blocked == {"demo_echo", "skill:s1", *names[:2]}
    assert sandbox_blocked_for(container, tools, SELECTED) == NONE
    assert _call_disabled("demo_echo", {}, blocked)
    assert _call_disabled("skill", {"name": "s1"}, blocked)
    assert not _call_disabled("skill", {"name": "s2"}, blocked)


def test_turn_adds_blocked_names_to_the_disabled_sets() -> None:
    def provider(selected: frozenset[str]) -> frozenset[str]:
        return NONE if "demo-ext" in selected else frozenset({"demo_echo", "skill:s1"})

    use_case = SimpleNamespace(_sandbox_provider=provider)
    request = SimpleNamespace(extra={"disabled_tools": ["read"]})
    StreamChatUseCase._apply_extension_sandbox(use_case, request)
    assert request.extra["disabled_tools"] == ["demo_echo", "read", "skill:s1"]
    assert request.extra["disabled_skills"] == ["s1"]

    inside = SimpleNamespace(extra={"active_extensions": ["demo-ext"]})
    StreamChatUseCase._apply_extension_sandbox(use_case, inside)
    assert set(inside.extra) == {"active_extensions"}


def test_discussion_use_case_accepts_the_provider() -> None:
    args = inspect.signature(OrchestrateDiscussionUseCase).parameters
    values = {n: None for n, p in args.items() if p.default is p.empty}
    use_case = OrchestrateDiscussionUseCase(**values, sandbox_provider=lambda _s: SELECTED)
    assert use_case._sandbox_blocked() == SELECTED
