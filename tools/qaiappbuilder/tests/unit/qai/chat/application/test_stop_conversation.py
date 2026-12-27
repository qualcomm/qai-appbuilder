# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""One Stop ends everything of ONE conversation; automatic turns stay held.

Field bug: after restarts one conversation ran under many tab ids at once, Stop
ended only one of those loops and the rest burned the user's whole token quota.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters.agent_session_coordinator import AgentSessionCoordinator
from qai.chat.application.use_cases.stop_conversation import StopConversationUseCase
from qai.chat.domain.ids import ConversationId, TabId

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

MINE = ConversationId("conv-mine")
OTHER = ConversationId("conv-other")


def _run(tab: str, conv: ConversationId) -> Any:
    return SimpleNamespace(tab_id=TabId.of(tab), conversation_id=conv)


async def test_everything_of_this_conversation_is_stopped_and_nothing_else() -> None:
    stopped_tabs: list[str] = []
    stopped_processes: list[str] = []
    marked: list[str] = []
    cancelled: list[str] = []
    held: list[ConversationId] = []

    class _StopChat:
        async def execute(self, request: Any) -> Any:
            stopped_tabs.append(request.tab_id.value)
            return SimpleNamespace(aborted=True)

    class _Tabs:
        async def find(self, tab_id: Any) -> Any:
            return SimpleNamespace(conversation_id=MINE)

    class _Sessions:
        async def find(self, sid: Any) -> Any:
            conv = MINE if sid.value == "sub-mine" else OTHER
            return SimpleNamespace(root_conversation_id=conv)

    class _Bridge:
        async def cancel(self, sid: str) -> bool:
            cancelled.append(sid)
            return True

    class _Processes:
        async def list(self, *, session_id: str | None = None) -> list[Any]:
            assert session_id == MINE.value
            return [
                SimpleNamespace(id="bgp_live", status="running"),
                SimpleNamespace(id="bgp_done", status="exited"),
            ]

        async def stop(self, process_id: str) -> None:
            stopped_processes.append(process_id)

    use_case = StopConversationUseCase(
        stop_chat=_StopChat(),
        abort_registry=SimpleNamespace(
            list_active=lambda: [SimpleNamespace(tab_id=TabId.of("tab-silent"))]
        ),
        broadcaster=SimpleNamespace(
            list_active=lambda: [
                _run("tab-shown", MINE),
                _run("tab-hidden-1", MINE),
                _run("tab-hidden-2", MINE),
                _run("tab-else", OTHER),
            ],
            mark_aborted=lambda *a, **k: None,
        ),
        tabs=_Tabs(),
        coordinator=SimpleNamespace(stop_conversation=held.append),
        subagent_abort_registry=SimpleNamespace(
            list_active=lambda: [
                SimpleNamespace(subagent_id="sub-mine"),
                SimpleNamespace(subagent_id="sub-other"),
            ]
        ),
        subagent_sessions=_Sessions(),
        sub_agent_bridge=_Bridge(),
        process_manager=_Processes(),
        dispatcher=SimpleNamespace(mark_user_stopped=marked.append),
    )

    result = await use_case.execute(MINE)

    assert held == [MINE]
    assert stopped_tabs == ["tab-shown", "tab-hidden-1", "tab-hidden-2", "tab-silent"]
    assert cancelled == ["sub-mine"]
    assert stopped_processes == marked == ["bgp_live"]
    assert result.process_ids == ("bgp_live",)


def _coordinator() -> tuple[AgentSessionCoordinator, list[str], asyncio.Event]:
    started: list[str] = []
    release = asyncio.Event()

    async def runner(tab_id: Any, conversation_id: Any, model_hint: Any) -> Any:
        started.append(tab_id.value)
        await release.wait()
        return None

    coord = AgentSessionCoordinator(headless_runner=runner, is_tab_streaming=lambda t: False)
    return coord, started, release


async def _notify(coord: AgentSessionCoordinator, tab: str, conv: ConversationId, key: str) -> None:
    await coord.notify(tab_id=TabId.of(tab), conversation_id=conv, dedup_key=key)
    await asyncio.sleep(0)


async def test_one_conversation_never_gets_two_automatic_turns_at_once() -> None:
    coord, started, release = _coordinator()

    for i in range(5):
        await _notify(coord, f"tab-{i}", MINE, "bgp:a:exited")
    await _notify(coord, "tab-9", OTHER, "bgp:b:exited")

    assert started == ["tab-0", "tab-9"]
    release.set()
    await asyncio.sleep(0.01)


async def test_after_stop_nothing_starts_until_the_user_sends_again() -> None:
    coord, started, release = _coordinator()
    release.set()

    coord.stop_conversation(MINE)
    await _notify(coord, "tab-1", MINE, "bgp:a:exited")
    await _notify(coord, "tab-2", OTHER, "bgp:b:exited")
    assert started == ["tab-2"]

    coord.resume_conversation(MINE)
    await _notify(coord, "tab-1", MINE, "bgp:c:exited")
    await asyncio.sleep(0.01)
    assert started == ["tab-2", "tab-1"]


async def test_stop_drops_work_queued_behind_a_live_turn() -> None:
    coord, started, _ = _coordinator()
    coord._is_tab_streaming = lambda t: True
    await _notify(coord, "tab-1", MINE, "bgp:a:exited")

    coord.stop_conversation(MINE)
    coord.on_tab_idle(TabId.of("tab-1"))

    assert started == []
    assert not coord.has_pending_work(TabId.of("tab-1"))


async def test_shutting_down_starts_no_turn() -> None:
    coord, started, _ = _coordinator()

    coord.suspend()
    await _notify(coord, "tab-1", MINE, "bgp:a:stopped")

    assert started == []
