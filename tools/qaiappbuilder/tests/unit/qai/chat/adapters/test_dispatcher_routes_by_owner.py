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
