# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A sub-agent's browser tabs do not collide with the main agent's.

Field bug: the browser (and its tab table) is shared by a whole conversation, and
the main agent and its sub-agents all default to a tab called ``main``. While a
test sub-agent was driving ``main``, the main agent closed ITS ``main`` - the
sub-agent's next call failed with ``no open tab named 'main'``.

A sub-agent's tab names now carry its own id. The model never sees the prefix
(tool results report the name it chose); the main agent's names are unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from qai.ai_coding.infrastructure.tools.errors import ToolError
from qai.ai_coding.infrastructure.tools.handlers.browser import tool_browser
from qai.platform.turn_soft_steer_ctx import set_tool_caller
from qai.platform.web_automation.session import BrowserSessionManager
from qai.platform.web_automation.tab import BrowserToolError

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SA1 = "01M9DGRTC9RPCE6G8HCAVKB7X7"
SA2 = "01M9DGRP43YNAXNZJQABNQFQVM"
CONV = "conv-1"


class _Page:
    async def close(self) -> None:
        return None


class _Handle:
    def __init__(self, name: str) -> None:
        self.name = name
        self.page = _Page()

    def url(self) -> str:
        return "about:blank"

    async def display_text(self, *a: Any, **k: Any) -> Any:  # pragma: no cover - unused
        return None


class _Manager:
    """Just enough of BrowserSessionManager: one shared tab table."""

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


def _as(agent: str):
    return set_tool_caller(agent, CONV)


async def _call(mgr: _Manager, agent: str, **args: Any) -> Any:
    with _as(agent):
        return await tool_browser(args, browser_manager=mgr)


async def test_the_main_agents_tab_name_is_unchanged() -> None:
    mgr = _Manager()
    await _call(mgr, "main", action="open", url="about:blank")
    assert list(mgr._tabs) == ["main"]


async def test_a_sub_agents_tab_carries_its_own_id() -> None:
    mgr = _Manager()
    await _call(mgr, SA1, action="open")
    (name,) = mgr._tabs
    assert name == f"{SA1[-8:]}-main"


async def test_the_model_only_ever_sees_the_name_it_chose() -> None:
    mgr = _Manager()
    out = await _call(mgr, SA1, action="open", name="game")
    assert out["tab"] == "game"
    assert "tab=game" in out["message"] and SA1[-8:] not in str(out)


async def test_two_agents_can_each_have_a_main_tab() -> None:
    mgr = _Manager()
    await _call(mgr, "main", action="open")
    await _call(mgr, SA1, action="open")
    await _call(mgr, SA2, action="open")
    assert len(mgr._tabs) == 3


async def test_the_main_agent_closing_main_leaves_a_sub_agents_main_alone() -> None:
    """The reported failure: main closed its tab, the sub-agent's next call died."""
    mgr = _Manager()
    await _call(mgr, "main", action="open")
    await _call(mgr, SA1, action="open")
    await _call(mgr, "main", action="close")
    mgr.get(f"{SA1[-8:]}-main")  # still there
    with pytest.raises(BrowserToolError):
        mgr.get("main")


async def test_a_sub_agent_closing_its_main_leaves_the_main_agents_alone() -> None:
    mgr = _Manager()
    await _call(mgr, "main", action="open")
    await _call(mgr, SA1, action="open")
    await _call(mgr, SA1, action="close")
    assert list(mgr._tabs) == ["main"]


async def test_close_all_by_a_sub_agent_closes_only_its_own_tabs() -> None:
    mgr = _Manager()
    await _call(mgr, "main", action="open")
    await _call(mgr, SA1, action="open", name="a")
    await _call(mgr, SA1, action="open", name="b")
    await _call(mgr, SA2, action="open", name="a")
    out = await _call(mgr, SA1, action="close", all=True)
    assert out["closed"] == 2
    assert sorted(mgr._tabs) == sorted(["main", f"{SA2[-8:]}-a"])


async def test_close_all_by_the_main_agent_still_closes_everything() -> None:
    mgr = _Manager()
    await _call(mgr, "main", action="open")
    await _call(mgr, SA1, action="open")
    await _call(mgr, "main", action="close", all=True)
    assert mgr._tabs == {}


async def test_a_sub_agent_cannot_kill_the_browser_while_others_are_open() -> None:
    killed: list[bool] = []
    mgr = _Manager()
    real = mgr.close

    async def spy(**kw: Any) -> int:
        killed.append(bool(kw.get("kill")))
        return await real(**kw)

    mgr.close = spy  # type: ignore[method-assign]
    await _call(mgr, "main", action="open")
    await _call(mgr, SA1, action="open")
    await _call(mgr, SA1, action="close", all=True, kill=True)
    assert not any(killed), "the sub-agent's kill must not dispose a browser others use"


async def test_a_sub_agent_that_is_last_may_kill() -> None:
    killed: list[bool] = []
    mgr = _Manager()
    real = mgr.close

    async def spy(**kw: Any) -> int:
        killed.append(bool(kw.get("kill")))
        return await real(**kw)

    mgr.close = spy  # type: ignore[method-assign]
    await _call(mgr, SA1, action="open")
    await _call(mgr, SA1, action="close", all=True, kill=True)
    assert killed[-1] is True


async def test_the_missing_tab_error_names_the_tab_the_model_asked_for() -> None:
    mgr = _Manager()
    with _as(SA1), pytest.raises(ToolError) as ei:
        await tool_browser({"action": "run", "name": "game", "code": "1"}, browser_manager=mgr)
    assert str(ei.value) == "browser: no open tab named 'game'"
    assert SA1[-8:] not in str(ei.value)


async def test_the_main_agents_missing_tab_error_is_unchanged() -> None:
    mgr = _Manager()
    with _as("main"), pytest.raises(ToolError) as ei:
        await tool_browser({"action": "run", "code": "1"}, browser_manager=mgr)
    assert str(ei.value) == "browser: no open tab named 'main'"


# --- the real manager's prefix-aware close -------------------------------------


async def test_the_real_manager_closes_by_prefix() -> None:
    import asyncio

    class _M(BrowserSessionManager):
        def _arm_idle_timer(self) -> None:  # the real one needs a running browser
            return None

    mgr = _M.__new__(_M)
    mgr._lock = asyncio.Lock()
    mgr._tabs = {"main": SimpleNamespace(handle=_Handle("main")),
                 "aaaa-main": SimpleNamespace(handle=_Handle("aaaa-main")),
                 "aaaa-x": SimpleNamespace(handle=_Handle("aaaa-x")),
                 "bbbb-main": SimpleNamespace(handle=_Handle("bbbb-main"))}
    closed = await mgr.close(all=True, prefix="aaaa-")
    assert closed == 2
    assert sorted(mgr._tabs) == ["bbbb-main", "main"]
