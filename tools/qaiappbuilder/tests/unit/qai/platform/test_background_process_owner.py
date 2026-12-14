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
import tempfile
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

def _sleeper() -> str:
    """A command that really stays alive on every shell the host may auto-select.

    ``python -c "import time; ..."`` does NOT: cmd.exe mangles its quoted argument and it is
    a ParserError in PowerShell, so the "sleeping" process dies within ~200 ms and every
    "still running" assertion races it. A script file has no quoting to get wrong.
    """
    script = Path(tempfile.mkdtemp(prefix="bgp_sleeper_")) / "sleep60.py"
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    return f"{sys.executable} {script}"


_SLEEP = _sleeper()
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
async def test_stop_owner_still_publishes_the_terminal_update_but_not_deleted(
    tmp_path: Path,
) -> None:
    """Other subscribers settle on the terminal update (job slot, UI card); ``Deleted`` is dropped.

    Keeping the owner from being told about its own cleanup is the notice mailbox's job (it is
    closed), NOT a reason to hide the event from everyone: hiding it left the process's job in
    the async-job ledger RUNNING for good, holding one of the shared concurrency slots.
    """
    from qai.platform.background_process.events import (
        BackgroundProcessDeleted,
        BackgroundProcessUpdated,
    )

    bus = EventBus()
    updated: list[str] = []
    deleted: list[str] = []

    async def _on_updated(envelope) -> None:
        updated.append(envelope.event.info.status)

    async def _on_deleted(envelope) -> None:
        deleted.append(envelope.event.process_id)

    # ``subscribe`` is a coroutine: without the ``await`` nothing is subscribed, the lists
    # stay empty and the test passes whatever the manager does.
    subs = [
        await bus.subscribe(BackgroundProcessUpdated, _on_updated),
        await bus.subscribe(BackgroundProcessDeleted, _on_deleted),
    ]
    mgr = SubprocessBackgroundProcessManager(events=bus, data_root=tmp_path)
    try:
        await _start(mgr, owner="SUBAGENT1")
        await asyncio.sleep(0.2)  # let the debounced "running" publish flush
        assert updated, "the subscription must be live, or this test proves nothing"
        updated.clear()
        await mgr.stop_owner(_CONV, "SUBAGENT1")
        await asyncio.sleep(0.8)  # longer than the publish debounce window
    finally:
        await mgr.shutdown()
        for sub in subs:
            await sub.unsubscribe()
    assert updated and updated[-1] == "stopped", updated  # the card / job ledger can settle
    assert deleted == []  # silent: the record is retired without a ``Deleted``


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


@pytest.mark.asyncio
async def test_stop_owner_stops_its_processes_concurrently(tmp_path: Path, monkeypatch) -> None:
    """Each kill may wait out a grace period; the owner's run is held open until they are all done.

    Asserts how many kills are IN FLIGHT at once, not wall-clock time: a real ``taskkill``
    alone takes 0.2-0.6 s here and more on a loaded CI runner, so a time budget made this
    flaky. Every stop reaches ``kill_session`` before its first await, so a concurrent
    implementation has all three inside the (held) kill together; a sequential one, one.
    """
    import qai.platform.background_process.manager as mod

    mgr = SubprocessBackgroundProcessManager(events=EventBus(), data_root=tmp_path)
    try:
        for _ in range(3):
            await _start(mgr, owner="SUBAGENT1")
        await asyncio.sleep(0.2)

        real_kill = mod.kill_module.kill_session
        in_flight = {"now": 0, "peak": 0}

        async def held_kill(**kw):  # noqa: ANN003, ANN202
            in_flight["now"] += 1
            in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
            try:
                await asyncio.sleep(0.3)  # the "grace period": the others must enter meanwhile
                return await real_kill(**kw)  # really kill: no process leaks out of the test
            finally:
                in_flight["now"] -= 1

        monkeypatch.setattr(mod.kill_module, "kill_session", held_kill)
        stopped = await mgr.stop_owner(_CONV, "SUBAGENT1")
        assert len(stopped) == 3
        assert in_flight["peak"] == 3, f"stops ran one after another (peak {in_flight['peak']})"
    finally:
        await mgr.shutdown()
