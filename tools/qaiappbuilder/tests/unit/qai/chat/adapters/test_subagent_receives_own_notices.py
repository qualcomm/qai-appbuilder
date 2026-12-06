# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A sub-agent hears back about the background processes IT started.

Before: a process's completion notice was written to the shared conversation and woke the main
agent, even when a sub-agent had started the process; the sub-agent itself got nothing although
``exec`` told it "the result will be delivered to you automatically".

Now the notice goes to the sub-agent's own mailbox (never the conversation, never the tab's
coordinator), the sub-agent folds it into its next round, and a sub-agent that is about to finish
while it still has unread notices / live processes gets one more round first.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from qai.chat.adapters.agent_notice_inbox import AgentNoticeInbox, format_notice_batch
from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.sub_agent_abort_registry import InMemorySubAgentAbortRegistry
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.application.ports import ToolInvocationRequest, ToolInvocationResult
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = pytest.mark.unit

USAGE = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}
PREFIX = "[System notification] "


# --------------------------------------------------------------------------- inbox
def test_inbox_is_fifo_per_agent_and_drain_empties_it() -> None:
    box = AgentNoticeInbox()
    assert box.post("a", dedup_key="k1", source_id="bgp1", text="one")
    assert box.post("a", dedup_key="k2", source_id="bgp2", text="two")
    assert box.post("b", dedup_key="k3", source_id="bgp3", text="other")
    assert box.has_pending("a")
    assert box.drain("a") == [("bgp1", "one"), ("bgp2", "two")]
    assert not box.has_pending("a")
    assert box.drain("a") == []
    assert box.drain("b") == [("bgp3", "other")]  # untouched by a's drain


def test_inbox_dedups_the_same_key_even_after_it_was_drained() -> None:
    box = AgentNoticeInbox()
    assert box.post("a", dedup_key="k", source_id="s", text="x")
    box.drain("a")
    assert not box.post("a", dedup_key="k", source_id="s", text="x")
    assert box.drain("a") == []


def test_inbox_is_bounded_and_ignores_empty() -> None:
    box = AgentNoticeInbox()
    assert not box.post("", dedup_key="k", source_id="s", text="x")
    assert not box.post("a", dedup_key="k", source_id="s", text="")
    for i in range(200):
        box.post("a", dedup_key=f"k{i}", source_id="s", text=str(i))
    drained = box.drain("a")
    assert len(drained) == 64 and drained[-1][1] == "199"


def test_inbox_discard_drops_everything() -> None:
    box = AgentNoticeInbox()
    box.post("a", dedup_key="k", source_id="s", text="x")
    assert box.discard("a") == 1 and not box.has_pending("a")


def test_batch_format_single_is_verbatim_and_many_get_a_header_per_source() -> None:
    assert format_notice_batch([("bgp1", "body")], prefix=PREFIX) == PREFIX + "body"
    many = format_notice_batch([("bgp1", "A out"), ("bgp2", "B out")], prefix=PREFIX)
    assert many.startswith(PREFIX + "2 background tasks have completed")
    assert "bgp1 \u2500\u2500\nA out" in many and "bgp2 \u2500\u2500\nB out" in many


# --------------------------------------------------------------------------- loop
class _Model:
    """Scripted per round; records every wire it was sent."""

    def __init__(self, script: list[str], on_round: Any = None) -> None:
        self.script = script  # per round: "tool" | "text"
        self.on_round = on_round
        self.calls = 0
        self.sent: list[list[dict]] = []

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        return self._frames(self.calls, request)

    async def _frames(self, n: int, request: Any) -> AsyncIterator[StreamFrame]:
        self.sent.append(list((request.extra or {}).get("messages") or []))
        if self.on_round is not None:
            await self.on_round(n)
        kind = self.script[min(n, len(self.script)) - 1]
        if kind == "tool":
            yield StreamFrame.tool_call(
                frame_id=f"t{n}", sequence=0, tool_name="read", arguments={"path": "a"}
            )
        else:
            yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text=f"answer {n}")
        yield StreamFrame.end(frame_id=f"e{n}", sequence=1, usage=dict(USAGE))


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return ({"type": "function", "function": {"name": "read", "parameters": {}}},)


class _Sessions:
    def __init__(self) -> None:
        self.saved: dict[str, Any] = {}

    async def save(self, session: Any, *, conn: Any = None) -> None:
        self.saved[session.id.value] = session

    async def find(self, session_id: Any) -> Any:
        return self.saved.get(session_id.value)


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


_HANDLERS: dict[int, AgentToolHandler] = {}


def _wire(model: _Model, *, inbox: AgentNoticeInbox | None, running: list[str] | None = None):
    registry = InMemorySubAgentAbortRegistry()
    sessions = _Sessions()
    handler = AgentToolHandler(
        llm=model,  # type: ignore[arg-type]
        tool_executor=_Tools(),
        sub_agent_sessions=sessions,
        abort_registry=registry,
        event_bus=_Bus(),
    )
    handler._notice_inbox = inbox  # noqa: SLF001
    asked: list[tuple[str, str]] = []
    if running is not None:

        async def _list(conversation_id: str, subagent_id: str) -> list[str]:
            asked.append((conversation_id, subagent_id))
            return list(running)

        handler._list_owned_processes = _list  # noqa: SLF001
    bridge = SubAgentBridge(
        async_job_manager=AsyncJobManager(max_running=4),
        agent_tool_handler_factory=lambda: handler,
        subagent_abort_registry=registry,
    )
    _HANDLERS[id(bridge)] = handler
    return bridge, sessions, asked


async def _run(bridge: SubAgentBridge) -> str:
    handle = await bridge.spawn(
        conv_id="conv-1", parent_depth=0, parent_agent_type=None, tab_id="tab-1",
        spawn_request=SubAgentSpawnRequest(prompt="look into it", agent_type="explore"),
    )
    for _ in range(300):
        job = bridge.status(handle.subagent_id)
        if job is not None and job.is_terminal:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    return handle.subagent_id


def _user_texts(wire: list[dict]) -> list[str]:
    return [m["content"] for m in wire if m.get("role") == "user" and isinstance(m.get("content"), str)]


async def test_a_notice_posted_mid_run_reaches_the_next_round_and_is_stored() -> None:
    box = AgentNoticeInbox()
    sid_holder: dict[str, str] = {}

    async def on_round(n: int) -> None:
        if n == 1:  # the process "finishes" while round 1 is streaming
            (sid,) = [k for k in sessions_ref[0].saved] or [None]
            sid_holder["sid"] = sid
            box.post(sid, dedup_key="bgp:1:failed", source_id="bgp_1", text="process bgp_1 failed: boom")

    model = _Model(["tool", "text"], on_round)
    bridge, sessions, _ = _wire(model, inbox=box)
    sessions_ref = [sessions]
    sid = await _run(bridge)

    assert sid_holder["sid"] == sid
    round2 = _user_texts(model.sent[1]) if len(model.sent) > 1 else []
    assert any(t == PREFIX + "process bgp_1 failed: boom" for t in round2)
    assert not box.has_pending(sid)  # consumed, not left behind
    # and it is part of the sub-agent's stored transcript (survives resume / reload)
    stored = " ".join(
        getattr(m.content, "text", "") or "" for m in sessions.saved[sid].messages
    )
    assert "process bgp_1 failed: boom" in stored


async def test_a_notice_for_another_agent_is_not_read() -> None:
    box = AgentNoticeInbox()
    box.post("someone-else", dedup_key="k", source_id="bgp_9", text="not yours")
    model = _Model(["tool", "text"])
    bridge, sessions, _ = _wire(model, inbox=box)
    await _run(bridge)
    assert all("not yours" not in t for w in model.sent for t in _user_texts(w))
    assert box.has_pending("someone-else")


async def test_a_notice_that_lands_as_the_agent_finishes_gets_one_more_round() -> None:
    box = AgentNoticeInbox()

    async def on_round(n: int) -> None:
        if n == 1:  # round 1 is the would-be final answer; the notice arrives during it
            sid = next(iter(sessions_ref[0].saved))
            box.post(sid, dedup_key="bgp:1:exited", source_id="bgp_1", text="bgp_1 exited 0: ready")

    model = _Model(["text", "text"], on_round)
    bridge, sessions, _ = _wire(model, inbox=box)
    sessions_ref = [sessions]
    await _run(bridge)
    assert model.calls == 2
    assert any("bgp_1 exited 0: ready" in t for t in _user_texts(model.sent[1]))


async def test_a_run_with_live_processes_is_told_once_before_finishing() -> None:
    box = AgentNoticeInbox()
    model = _Model(["text", "text", "text"])
    bridge, _, asked = _wire(model, inbox=box, running=["bgp_7 (http.server)"])
    sid = await _run(bridge)
    assert model.calls == 2  # one extra round, not an endless loop
    hint = [t for t in _user_texts(model.sent[1]) if "still running" in t]
    assert len(hint) == 1 and "bgp_7 (http.server)" in hint[0] and hint[0].startswith(PREFIX)
    assert asked and all(a == ("conv-1", sid) for a in asked)


async def test_nothing_running_and_no_notices_means_no_extra_round() -> None:
    model = _Model(["tool", "text"])
    bridge, _, _ = _wire(model, inbox=AgentNoticeInbox(), running=[])
    await _run(bridge)
    assert model.calls == 2


async def test_without_a_mailbox_the_loop_is_unchanged() -> None:
    model = _Model(["tool", "text"])
    bridge, _, _ = _wire(model, inbox=None)
    sid = await _run(bridge)
    job = bridge.status(sid)
    assert job is not None and job.is_terminal and model.calls == 2


async def test_a_failing_process_listing_never_breaks_the_run() -> None:
    model = _Model(["text"])
    bridge, _, _ = _wire(model, inbox=AgentNoticeInbox())

    async def _boom(conversation_id: str, subagent_id: str) -> list[str]:
        raise RuntimeError("manager down")

    _HANDLERS[id(bridge)]._list_owned_processes = _boom  # noqa: SLF001
    sid = await _run(bridge)
    job = bridge.status(sid)
    assert job is not None and job.is_terminal and model.calls == 1
