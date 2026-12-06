# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A background process records WHICH agent started it, and can be stopped by owner.

``session_id`` is the conversation id, shared by the main agent and every sub-agent, so it
cannot say who started a process. ``owner_agent_id`` can: ``"main"`` for the main agent, the
sub-agent id otherwise. When a sub-agent's loop ends, what it left running must not outlive it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from qai.platform.background_process.manager import SubprocessBackgroundProcessManager
from qai.platform.background_process.ports import (
    MAIN_AGENT_ID,
    StartInput,
)
from qai.platform.background_process.tool_handlers import handle_background_process
from qai.platform.events import EventBus

pytestmark = pytest.mark.unit

_SLEEP = f'"{sys.executable}" -c "import time; time.sleep(60)"'
_CONV = "01CONVERSATIONAAAAAAAAAAAA"


@pytest.fixture
async def manager(tmp_path: Path):
    mgr = SubprocessBackgroundProcessManager(events=EventBus(), data_root=tmp_path)
    try:
        yield mgr
    finally:
        await mgr.shutdown()


async def _start(mgr, owner: str | None = None, conv: str = _CONV):
    kwargs = {} if owner is None else {"owner_agent_id": owner}
    return await mgr.start(StartInput(session_id=conv, command=_SLEEP, **kwargs))


def test_main_agent_id_is_a_non_empty_constant() -> None:
    assert MAIN_AGENT_ID == "main"


def test_start_input_rejects_an_empty_owner() -> None:
    with pytest.raises(ValueError):
        StartInput(session_id=_CONV, command="x", owner_agent_id="")


@pytest.mark.asyncio
async def test_owner_defaults_to_main_agent(manager) -> None:
    info = await _start(manager)
    assert info.owner_agent_id == MAIN_AGENT_ID


@pytest.mark.asyncio
async def test_owner_is_recorded_and_survives_status_updates(manager) -> None:
    info = await _start(manager, owner="SUBAGENT1")
    assert info.owner_agent_id == "SUBAGENT1"
    # Every later snapshot is rebuilt with ``dataclasses.replace``; the owner must persist.
    again = await manager.get(info.id)
    assert again is not None and again.owner_agent_id == "SUBAGENT1"


@pytest.mark.asyncio
async def test_tool_handler_records_the_calling_agent(manager) -> None:
    result = await handle_background_process(
        {"action": "start", "command": _SLEEP},
        manager=manager,
        session_id=_CONV,
        owner_agent_id="SUBAGENT1",
    )
    assert result["ok"] is True
    assert result["process"]["owner_agent_id"] == "SUBAGENT1"


@pytest.mark.asyncio
async def test_tool_handler_defaults_to_main_agent(manager) -> None:
    result = await handle_background_process(
        {"action": "start", "command": _SLEEP}, manager=manager, session_id=_CONV
    )
    assert result["process"]["owner_agent_id"] == MAIN_AGENT_ID


@pytest.mark.asyncio
async def test_stop_owner_stops_only_that_agents_live_processes(manager) -> None:
    mine = await _start(manager, owner="SUBAGENT1")
    other_sub = await _start(manager, owner="SUBAGENT2")
    main = await _start(manager)  # main agent
    other_conv = await _start(manager, owner="SUBAGENT1", conv="01OTHERCONVERSATIONAAAAA")

    stopped = await manager.stop_owner(_CONV, "SUBAGENT1")

    assert [i.id for i in stopped] == [mine.id]
    # Everyone else keeps running: another sub-agent, the main agent, and the same
    # sub-agent id in a DIFFERENT conversation.
    for keep in (other_sub, main, other_conv):
        got = await manager.get(keep.id)
        assert got is not None and got.status in ("starting", "running"), keep.id
    # The stopped one is gone (silent teardown retires the record).
    assert await manager.get(mine.id) is None


@pytest.mark.asyncio
async def test_stop_owner_is_silent_no_completion_event(tmp_path: Path) -> None:
    """The owner is gone, so a completion event would only wake an agent with nothing to do."""
    from qai.platform.background_process.events import BackgroundProcessUpdated

    bus = EventBus()
    seen: list[str] = []

    async def _on(envelope) -> None:
        ev = envelope.event
        if isinstance(ev, BackgroundProcessUpdated):
            seen.append(ev.info.status)

    # ``subscribe`` is a coroutine: without the ``await`` nothing is subscribed, ``seen``
    # stays empty and this test passes whatever the manager does.
    sub = await bus.subscribe(BackgroundProcessUpdated, _on)
    mgr = SubprocessBackgroundProcessManager(events=bus, data_root=tmp_path)
    try:
        info = await _start(mgr, owner="SUBAGENT1")
        await asyncio.sleep(0.2)  # let the debounced "running" publish flush
        assert seen, "the subscription must be live, or this test proves nothing"
        seen.clear()
        await mgr.stop_owner(_CONV, "SUBAGENT1")
        await asyncio.sleep(0.8)  # longer than the publish debounce window
    finally:
        await mgr.shutdown()
        await sub.unsubscribe()
    # Nothing at all - not ``stopping`` and not ``stopped`` either: the owner is gone.
    assert seen == [], f"unexpected notice(s) for {info.id}: {seen}"


@pytest.mark.asyncio
async def test_stop_owner_ignores_already_finished_processes(manager) -> None:
    done = await manager.start(
        StartInput(
            session_id=_CONV,
            command=f'"{sys.executable}" -c "pass"',
            owner_agent_id="SUBAGENT1",
        )
    )
    await manager.wait(done.id, timeout_s=10)
    assert await manager.stop_owner(_CONV, "SUBAGENT1") == []


@pytest.mark.asyncio
async def test_stop_owner_with_nothing_running_is_a_noop(manager) -> None:
    assert await manager.stop_owner(_CONV, "NOBODY") == []
