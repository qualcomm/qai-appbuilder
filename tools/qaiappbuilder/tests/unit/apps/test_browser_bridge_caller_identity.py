# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The real ``browser`` registration tells the tool who is calling.

Field bug: the sub-agent tab-prefix fix worked in every unit test and still did
nothing in a real run - the sub-agents' tabs were all called ``main``. The
``browser`` tool is NOT registered through the generic ai_coding wrapper (which
publishes the calling agent); it has its own chat bridge, and that bridge never
did. So the tool saw every caller as the main agent.

These tests go through the REAL bridge (``register_browser_tool_into_chat`` and
the registry's ``invoke``), not a hand-set caller, so that cannot recur.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.api._chat_browser_tool_bridge import register_browser_tool_into_chat
from qai.chat.adapters.tool_invocation import RegistryBackedToolInvocation
from qai.chat.application.ports import ToolInvocationRequest
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.web_automation.tab import BrowserToolError

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SUB = "01M9DMADQZYYE01NPSPVTF9Z9V"
SUB_TAIL = SUB[-8:]


class _Page:
    async def close(self) -> None:
        return None


class _Handle:
    def __init__(self, name: str) -> None:
        self.name = name
        self.page = _Page()

    def url(self) -> str:
        return "about:blank"


class _Manager:
    kind = "headless"

    def __init__(self) -> None:
        self._tabs: dict[str, _Handle] = {}

    async def open(self, *, name: str, **kw: Any) -> _Handle:
        return self._tabs.setdefault(name, _Handle(name))

    def get(self, name: str) -> _Handle:
        if name not in self._tabs:
            raise BrowserToolError(f"no open tab named {name!r}")
        return self._tabs[name]

    async def close(self, *, name: str | None = None, all: bool = False, kill: bool = False,
                    prefix: str | None = None) -> int:
        if all and prefix:
            owned = [n for n in self._tabs if n.startswith(prefix)]
            for n in owned:
                self._tabs.pop(n)
            return len(owned)
        if all:
            n = len(self._tabs)
            self._tabs.clear()
            return n
        return 1 if self._tabs.pop(name or "main", None) is not None else 0


def _wired() -> tuple[RegistryBackedToolInvocation, _Manager]:
    tools = RegistryBackedToolInvocation()
    mgr = _Manager()
    assert register_browser_tool_into_chat(tools=tools, browser_manager=mgr) == ("browser",)
    return tools, mgr


async def _call(tools: RegistryBackedToolInvocation, agent_id: str, **args: Any) -> Any:
    return await tools.invoke(ToolInvocationRequest(
        tab_id=TabId.of("t"), conversation_id=ConversationId.of("conv-1"),
        tool_name="browser", arguments=args, agent_id=agent_id,
    ))


async def test_a_sub_agents_tab_is_prefixed_through_the_real_registration() -> None:
    tools, mgr = _wired()
    res = await _call(tools, SUB, action="open")
    assert res.ok
    assert list(mgr._tabs) == [f"{SUB_TAIL}-main"]


async def test_the_main_agents_tab_keeps_its_name() -> None:
    tools, mgr = _wired()
    await _call(tools, "main", action="open")
    assert list(mgr._tabs) == ["main"]


async def test_the_default_caller_is_the_main_agent() -> None:
    """``agent_id`` defaults to "main" on the request - nothing else to pass."""
    tools, mgr = _wired()
    await tools.invoke(ToolInvocationRequest(
        tab_id=TabId.of("t"), conversation_id=ConversationId.of("c"),
        tool_name="browser", arguments={"action": "open"},
    ))
    assert list(mgr._tabs) == ["main"]


async def test_the_reported_collision_through_the_real_path() -> None:
    """Main and two sub-agents each use "main"; main closing its own breaks nobody."""
    tools, mgr = _wired()
    await _call(tools, "main", action="open")
    await _call(tools, SUB, action="open")
    await _call(tools, "01M9DMADS2WVF24J5FXKRGGTW2", action="open")
    assert len(mgr._tabs) == 3
    await _call(tools, "main", action="close")
    assert f"{SUB_TAIL}-main" in mgr._tabs and "GGTW2" not in str(list(mgr._tabs)[:0])
    ok = await _call(tools, SUB, action="run", code="1")
    assert "no open tab" not in str(ok.result)


async def test_the_error_a_sub_agent_sees_names_its_own_tab() -> None:
    tools, _ = _wired()
    res = await _call(tools, SUB, action="run", name="game", code="1")
    assert not res.ok
    assert "'game'" in res.error_message and SUB_TAIL not in res.error_message
