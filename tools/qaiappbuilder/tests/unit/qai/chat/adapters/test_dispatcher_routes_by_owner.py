# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A background process's completion goes to the agent that started it.

* started by the main agent  -> persisted ``system_notice`` row + coordinator (unchanged);
* started by a sub-agent     -> that sub-agent's mailbox ONLY: no row in the conversation, no
  wake-up of the shared tab, and it must not depend on a live tab existing;
* either way the process is bound to the user task that started it, so the follow-up turn it
  triggers is booked to that task instead of opening a new one.
"""

from __future__ import annotations

from typing import Any

import pytest

from qai.chat.adapters.agent_notice_inbox import AgentNoticeInbox
from qai.chat.adapters.background_job_dispatcher import BackgroundJobDispatcher
from qai.chat.application.task_usage_ledger import TaskUsageLedger
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.background_process.events import BackgroundProcessUpdated
from qai.platform.background_process.ports import Info, Time
from qai.platform.ids import UlidGenerator

pytestmark = pytest.mark.unit

CONV = "conv-1"


def _sleeper(directory) -> str:
    """A command that really stays alive on any shell the host auto-selects (no quoting to mangle)."""
    import sys

    script = directory / "sleep30.py"
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    return f"{sys.executable} {script}"


def _info(status: str, *, owner: str, pid_id: str = "bgp_aaa", exit_code: int | None = None) -> Info:
    return Info(
        id=pid_id, session_id=CONV, pid=123, command="python -m http.server", cwd="C:/w",
        description="http server", ports=(), status=status, lifetime="session", ready=False,
        exit_code=exit_code, signal=None, output="boom: cannot start",
        time=Time(started=1, updated=2, ended=3 if status in ("exited", "failed", "stopped") else None),
        owner_agent_id=owner,
    )


class _Envelope:
    def __init__(self, event: Any) -> None:
        self.event = event


class _Coordinator:
    def __init__(self) -> None:
        self.notified: list[str] = []

    async def notify(self, *, tab_id: Any, conversation_id: Any, dedup_key: str, model_hint: Any) -> None:
        self.notified.append(dedup_key)

    def register_pending_future(self, **kw: Any) -> None:
        return None


class _Conv:
    messages: tuple = ()


class _Conversations:
    def __init__(self) -> None:
        self.appended: list[Any] = []

    async def get(self, cid: Any) -> Any:
        return _Conv()


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


def _make(*, with_tab: bool, inbox: AgentNoticeInbox | None, ledger: TaskUsageLedger | None):
    coord = _Coordinator()
    writes: list[Any] = []

    class _D(BackgroundJobDispatcher):  # no __slots__: lets the test stub the two I/O seams
        async def _resolve_bgp_owner(self, session_id: str):  # type: ignore[override]
            return (TabId.of("tab-1"), ConversationId(CONV)) if with_tab else None

        async def _submit_notice_write(self, *, conversation_id: Any, message: Any):  # type: ignore[override]
            writes.append(message)

            async def _ack() -> None:
                return None

            return _ack()

    d = _D(
        bus=_Bus(), conversations=_Conversations(), coordinator=coord, ids=UlidGenerator(),  # type: ignore[arg-type]
        agent_notice_inbox=inbox, task_ledger=ledger,
    )
    return d, coord, writes

async def _terminal(d: BackgroundJobDispatcher, info: Info) -> None:
    await d._on_bg_updated(_Envelope(BackgroundProcessUpdated(info=info, scope="global")))  # noqa: SLF001


async def test_main_agents_process_still_goes_to_the_conversation_and_the_coordinator() -> None:
    inbox = AgentNoticeInbox()
    d, coord, writes = _make(with_tab=True, inbox=inbox, ledger=None)
    await _terminal(d, _info("failed", owner="main", exit_code=1))
    assert len(writes) == 1 and coord.notified == ["bgp:bgp_aaa:failed"]
    assert not inbox.has_pending("main")


async def test_a_subagents_process_goes_to_its_mailbox_only() -> None:
    inbox = AgentNoticeInbox()
    d, coord, writes = _make(with_tab=True, inbox=inbox, ledger=None)
    await _terminal(d, _info("failed", owner="SUB1", exit_code=1))
    assert writes == [] and coord.notified == []  # nothing in the conversation, tab not woken
    (item,) = inbox.drain("SUB1")
    assert item[0] == "bgp_aaa" and "boom: cannot start" in item[1]


async def test_a_subagents_notice_does_not_need_a_live_tab() -> None:
    inbox = AgentNoticeInbox()
    d, _, _ = _make(with_tab=False, inbox=inbox, ledger=None)
    await _terminal(d, _info("failed", owner="SUB1", exit_code=1))
    assert inbox.has_pending("SUB1")


async def test_the_same_terminal_event_twice_delivers_once() -> None:
    inbox = AgentNoticeInbox()
    d, _, _ = _make(with_tab=True, inbox=inbox, ledger=None)
    for _ in range(3):
        await _terminal(d, _info("failed", owner="SUB1", exit_code=1))
    assert len(inbox.drain("SUB1")) == 1


async def test_without_a_mailbox_a_subagents_process_takes_the_old_path() -> None:
    d, coord, writes = _make(with_tab=True, inbox=None, ledger=None)
    await _terminal(d, _info("failed", owner="SUB1", exit_code=1))
    assert len(writes) == 1 and coord.notified == ["bgp:bgp_aaa:failed"]


# ---------------------------------------------------------------- task attribution
def _ledger_with_task() -> TaskUsageLedger:
    led = TaskUsageLedger()
    led.open_task("T1", conversation_id=CONV, started_ms=0, model=None)
    return led


def test_ledger_binds_a_process_to_a_task_once() -> None:
    led = _ledger_with_task()
    assert led.bind_process("bgp_1", "T1")
    assert led.task_for_subagent("bgp_1") == "T1"
    led.open_task("T2", conversation_id=CONV, started_ms=5, model=None)
    assert not led.bind_process("bgp_1", "T2")  # first binding wins
    assert led.task_for_subagent("bgp_1") == "T1"
    assert not led.bind_process("bgp_2", "no-such-task")
    assert not led.bind_process(None, "T1")


async def test_a_main_agent_process_is_bound_to_the_conversations_current_task() -> None:
    led = _ledger_with_task()
    d, _, _ = _make(with_tab=True, inbox=AgentNoticeInbox(), ledger=led)
    await d._on_bg_updated(_Envelope(BackgroundProcessUpdated(info=_info("running", owner="main"), scope="global")))  # noqa: SLF001
    assert led.task_for_subagent("bgp_aaa") == "T1"


async def test_a_subagents_process_is_bound_to_the_subagents_task() -> None:
    led = _ledger_with_task()
    led.open_task("T2", conversation_id=CONV, started_ms=9, model=None)  # newer, unrelated
    led.begin_subagent("T1", "SUB1", "explore")
    d, _, _ = _make(with_tab=True, inbox=AgentNoticeInbox(), ledger=led)
    await d._on_bg_updated(_Envelope(BackgroundProcessUpdated(info=_info("running", owner="SUB1"), scope="global")))  # noqa: SLF001
    assert led.task_for_subagent("bgp_aaa") == "T1"


async def test_a_ledger_failure_never_breaks_delivery() -> None:
    class _Boom:
        def task_for_subagent(self, *_: Any) -> None:
            raise RuntimeError("x")

        def latest_task(self, *_: Any) -> None:
            raise RuntimeError("x")

    d, coord, writes = _make(with_tab=True, inbox=AgentNoticeInbox(), ledger=_Boom())  # type: ignore[arg-type]
    await _terminal(d, _info("failed", owner="main", exit_code=1))
    assert len(writes) == 1 and coord.notified


# ---------------------------------------------------------------- end to end: _bind_task
async def test_a_process_failure_followup_is_booked_to_the_task_that_started_it() -> None:
    """The reported bug: each failed background process opened its OWN task card."""
    from types import SimpleNamespace

    from qai.chat.application.use_cases.streaming import StreamChatUseCase
    from qai.chat.domain.content import MessageContent, MessageRole
    from qai.chat.domain.ids import MessageId
    from qai.chat.domain.message import (
        SYSTEM_NOTICE_META_SOURCE_ID,
        Message,
    )
    from datetime import UTC, datetime

    led = TaskUsageLedger()
    led.open_task("T1", conversation_id=CONV, started_ms=0, model=None)
    d, _, writes = _make(with_tab=True, inbox=AgentNoticeInbox(), ledger=led)
    # the process starts while T1 is the conversation's task, then fails
    await d._on_bg_updated(_Envelope(BackgroundProcessUpdated(info=_info("running", owner="main"), scope="global")))  # noqa: SLF001
    await _terminal(d, _info("failed", owner="main", exit_code=1))
    (notice,) = writes
    assert notice.meta[SYSTEM_NOTICE_META_SOURCE_ID] == "bgp_aaa"

    # the user has since sent another message (T2 is now the latest task)
    led.open_task("T2", conversation_id=CONV, started_ms=50, model=None)

    now = datetime.now(UTC)
    followup_anchor = Message(
        id=MessageId("u-followup"), role=MessageRole.USER,
        content=MessageContent("x"), created_at=now,
    )
    conv = SimpleNamespace(id=SimpleNamespace(value=CONV), messages=(notice,))
    request = SimpleNamespace(headless=True, extra={}, model_hint=None)
    uc = SimpleNamespace(_task_ledger=led)
    StreamChatUseCase._bind_task(  # noqa: SLF001
        uc, conv=conv, request=request, user_msg=followup_anchor, started_ms=99,
    )
    assert request.extra["_task_id"] == "T1"  # not a fresh task, not T2
    assert not led.has_task("u-followup")


async def test_an_unknown_notice_source_still_opens_a_fresh_task() -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from qai.chat.application.use_cases.streaming import StreamChatUseCase
    from qai.chat.domain.content import MessageContent, MessageRole
    from qai.chat.domain.ids import MessageId
    from qai.chat.domain.message import Message

    led = TaskUsageLedger()
    d, _, writes = _make(with_tab=True, inbox=AgentNoticeInbox(), ledger=led)
    await _terminal(d, _info("failed", owner="main", exit_code=1))  # no task was ever open
    (notice,) = writes
    anchor = Message(
        id=MessageId("u-new"), role=MessageRole.USER,
        content=MessageContent("x"), created_at=datetime.now(UTC),
    )
    conv = SimpleNamespace(id=SimpleNamespace(value=CONV), messages=(notice,))
    request = SimpleNamespace(headless=True, extra={}, model_hint=None)
    StreamChatUseCase._bind_task(  # noqa: SLF001
        SimpleNamespace(_task_ledger=led), conv=conv, request=request, user_msg=anchor, started_ms=1,
    )
    assert request.extra["_task_id"] == "u-new" and led.has_task("u-new")


# ------------------------------------------------------------------ review follow-ups
async def test_a_process_that_died_before_it_was_seen_running_binds_to_the_task_at_its_start() -> None:
    """First sighting is its terminal event; a NEWER task must not steal it."""
    led = TaskUsageLedger()
    led.open_task("T1", conversation_id=CONV, started_ms=0, model=None)
    led.open_task("T2", conversation_id=CONV, started_ms=500, model=None)  # opened after the start
    d, _, _ = _make(with_tab=True, inbox=AgentNoticeInbox(), ledger=led)
    # _info() starts the process at t=1ms: T1 was the task in flight, T2 did not exist yet.
    await _terminal(d, _info("failed", owner="main", exit_code=1))
    assert led.task_for_subagent("bgp_aaa") == "T1"


def test_ledger_task_at_picks_the_latest_task_started_at_or_before() -> None:
    led = TaskUsageLedger()
    led.open_task("A", conversation_id="c", started_ms=10, model=None)
    led.open_task("B", conversation_id="c", started_ms=20, model=None)
    led.open_task("X", conversation_id="other", started_ms=15, model=None)
    assert led.task_at("c", 5) is None
    assert led.task_at("c", 10) == "A" and led.task_at("c", 19) == "A"
    assert led.task_at("c", 20) == "B" and led.task_at("c", 10**9) == "B"
    assert led.task_at("nobody", 99) is None


async def test_a_result_collected_with_wait_is_taken_back_out_of_the_mailbox() -> None:
    """The exit event beat the ``wait`` call into the mailbox: the agent must not read it twice."""
    inbox = AgentNoticeInbox()
    d, _, _ = _make(with_tab=True, inbox=inbox, ledger=None)
    await _terminal(d, _info("failed", owner="SUB1", exit_code=1))
    assert inbox.has_pending("SUB1")
    d.mark_delivered("bgp:bgp_aaa:failed")  # what the wait tool does
    assert inbox.drain("SUB1") == []


async def test_wait_before_the_event_suppresses_it_as_before() -> None:
    inbox = AgentNoticeInbox()
    d, _, _ = _make(with_tab=True, inbox=inbox, ledger=None)
    d.mark_delivered("bgp:bgp_aaa:failed")
    await _terminal(d, _info("failed", owner="SUB1", exit_code=1))
    assert inbox.drain("SUB1") == []


def test_a_closed_mailbox_drops_what_is_queued_and_refuses_the_rest() -> None:
    box = AgentNoticeInbox()
    box.post("S", dedup_key="a", source_id="s", text="x")
    assert box.close("S") == 1
    assert not box.post("S", dedup_key="b", source_id="s", text="late")  # run is over
    assert box.drain("S") == [] and not box.has_pending("S")
    assert box.post("OTHER", dedup_key="c", source_id="s", text="fine")  # others unaffected


def test_a_resumed_agent_gets_a_clean_open_mailbox() -> None:
    box = AgentNoticeInbox()
    box.post("S", dedup_key="same", source_id="s", text="old")
    box.close("S")
    box.open("S")
    # accepts again, and a reused key from the previous run is not mistaken for a duplicate
    assert box.post("S", dedup_key="same", source_id="s", text="new")
    assert box.drain("S") == [("s", "new")]


def test_retract_removes_only_the_matching_notice() -> None:
    box = AgentNoticeInbox()
    box.post("S", dedup_key="a", source_id="1", text="one")
    box.post("S", dedup_key="b", source_id="2", text="two")
    assert box.retract("a") == 1
    assert box.drain("S") == [("2", "two")]
    assert box.retract("nope") == 0


async def test_end_to_end_stopping_a_subagents_process_leaves_nothing_in_any_mailbox(tmp_path) -> None:
    """Real manager + real bus + real dispatcher: the stop events must not reach a mailbox."""
    import asyncio
    import sys

    from qai.platform.background_process.manager import SubprocessBackgroundProcessManager
    from qai.platform.background_process.ports import StartInput
    from qai.platform.events import EventBus

    bus = EventBus()
    inbox = AgentNoticeInbox()
    mgr = SubprocessBackgroundProcessManager(events=bus, data_root=tmp_path)
    d = BackgroundJobDispatcher(
        bus=bus, conversations=_Conversations(), coordinator=_Coordinator(),  # type: ignore[arg-type]
        ids=UlidGenerator(), agent_notice_inbox=inbox,
    )
    await d.start()
    try:
        info = await mgr.start(StartInput(
            session_id=CONV, command=_sleeper(tmp_path),
            owner_agent_id="SUB1",
        ))
        await asyncio.sleep(0.3)
        await mgr.stop_owner(CONV, "SUB1")   # the sub-agent's run ended
        inbox.close("SUB1")                   # ... and its mailbox with it
        await asyncio.sleep(1.0)              # let every published event reach the dispatcher
        assert not inbox.has_pending("SUB1"), info.id
    finally:
        await d.stop()
        await mgr.shutdown()


async def test_end_to_end_a_process_that_exits_by_itself_reaches_its_owner(tmp_path) -> None:
    import asyncio
    import sys

    from qai.platform.background_process.manager import SubprocessBackgroundProcessManager
    from qai.platform.background_process.ports import StartInput
    from qai.platform.events import EventBus

    bus = EventBus()
    inbox = AgentNoticeInbox()
    mgr = SubprocessBackgroundProcessManager(events=bus, data_root=tmp_path)
    d = BackgroundJobDispatcher(
        bus=bus, conversations=_Conversations(), coordinator=_Coordinator(),  # type: ignore[arg-type]
        ids=UlidGenerator(), agent_notice_inbox=inbox,
    )
    await d.start()
    try:
        await mgr.start(StartInput(
            session_id=CONV, command=f'"{sys.executable}" -c "import sys; sys.exit(3)"',
            owner_agent_id="SUB1",
        ))
        for _ in range(60):
            if inbox.has_pending("SUB1"):
                break
            await asyncio.sleep(0.1)
        (item,) = inbox.drain("SUB1")
        assert item[0].startswith("bgp")
    finally:
        await d.stop()
        await mgr.shutdown()


async def test_end_to_end_stopping_a_subagents_process_frees_its_concurrency_slot(tmp_path) -> None:
    """The stop must still settle the process's job in the async-job ledger.

    A muted stop published no terminal event, so the job registered when the process went
    ``running`` was never completed: it kept one of the (default 16) shared slots for the life of
    the server, and the front-end card never left "running".
    """
    import asyncio
    import sys

    from qai.chat.adapters.async_job_manager import AsyncJobManager, AsyncJobStatus
    from qai.platform.background_process.manager import SubprocessBackgroundProcessManager
    from qai.platform.background_process.ports import StartInput
    from qai.platform.events import EventBus

    bus = EventBus()
    inbox = AgentNoticeInbox()
    ajm = AsyncJobManager(max_running=1)
    mgr = SubprocessBackgroundProcessManager(events=bus, data_root=tmp_path)
    d = BackgroundJobDispatcher(
        bus=bus, conversations=_Conversations(), coordinator=_Coordinator(),  # type: ignore[arg-type]
        ids=UlidGenerator(), agent_notice_inbox=inbox, async_job_manager=ajm,
    )

    class _D(BackgroundJobDispatcher):
        async def _resolve_bgp_owner(self, session_id: str):  # type: ignore[override]
            return TabId.of("tab-1"), ConversationId(CONV)

    d = _D(
        bus=bus, conversations=_Conversations(), coordinator=_Coordinator(),  # type: ignore[arg-type]
        ids=UlidGenerator(), agent_notice_inbox=inbox, async_job_manager=ajm,
    )
    seen: list[str] = []

    async def _spy(envelope) -> None:
        seen.append(envelope.event.info.status)

    from qai.platform.background_process.events import BackgroundProcessUpdated

    spy = await bus.subscribe(BackgroundProcessUpdated, _spy)
    await d.start()
    try:
        await mgr.start(StartInput(
            session_id=CONV, command=_sleeper(tmp_path),
            owner_agent_id="SUB1",
        ))
        for _ in range(40):  # wait for the job to be registered (first ``running`` event)
            if d._bgp_job_ids:  # noqa: SLF001
                break
            await asyncio.sleep(0.05)
        (job_id,) = d._bgp_job_ids.values()  # noqa: SLF001
        assert ajm.get(job_id).status is AsyncJobStatus.RUNNING

        await mgr.stop_owner(CONV, "SUB1")
        inbox.close("SUB1")
        for _ in range(40):
            if ajm.get(job_id).is_terminal:
                break
            await asyncio.sleep(0.05)

        assert ajm.get(job_id).is_terminal, f"slot never released; events seen: {seen}"
        assert not inbox.has_pending("SUB1")  # and the stale notice still did not queue
        # the freed slot is usable again
        again = await ajm.register_job(kind=__import__("qai.chat.adapters.async_job_manager", fromlist=["AsyncJobKind"]).AsyncJobKind.BASH, owner_id=CONV)
        assert ajm.get(again).status is AsyncJobStatus.RUNNING
    finally:
        await spy.unsubscribe()
        await d.stop()
        await mgr.shutdown()
