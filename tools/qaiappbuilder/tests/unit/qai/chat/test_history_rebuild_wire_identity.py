# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Next-turn history rebuilt from the DB must equal what the model was sent.

Within one user turn the agentic loop grows an in-memory wire
(``_append_tool_round``); the NEXT user turn rebuilds history from the
persisted cards (``rebuild_history_wire_messages``).  Before this fix the two
differed byte-wise for every tool round (random ``frame_id`` instead of the
provider ``tool_call_id``; ``""`` instead of ``None`` assistant content;
``"(no output)"`` instead of the empty string actually sent), so providers'
automatic prefix caches were invalidated at the first tool round of the
previous turn.

Old persisted cards (no ``tool_call_id`` key) must keep rebuilding exactly as
before so an upgrade never causes a one-off cache miss.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from itertools import count
from typing import Any

from qai.chat.application.use_cases._agentic_kernel import (
    build_assistant_tool_calls_block,
    build_tool_reply_blocks,
)
from qai.chat.application.use_cases._streaming_helpers import (
    build_tool_call_message,
    rebuild_history_wire_messages,
)
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import MessageId
from qai.chat.domain.message import Message
from qai.chat.domain.stream_frame import StreamFrame

_NOW = datetime(2026, 12, 10, tzinfo=UTC)


class _Ids:
    def __init__(self) -> None:
        self._n = count(1)

    def new_id(self) -> str:
        return f"id{next(self._n):04d}"


class _Conv:
    def __init__(self) -> None:
        self.messages: list[Message] = []

    def append_message(self, msg: Message) -> None:
        self.messages.append(msg)


def _user(ids: _Ids) -> Message:
    return Message(
        id=MessageId.generate(ids),
        role=MessageRole.USER,
        content=MessageContent(text="go"),
        created_at=_NOW,
    )


def _round(
    ids: _Ids,
    round_index: int,
    calls: list[tuple[str, dict[str, Any], str | None, str]],
    lead_in: str | None,
) -> tuple[list[StreamFrame], list[StreamFrame]]:
    """Frames for one round. ``calls`` = (tool, args, provider_id|None, result)."""
    tcs: list[StreamFrame] = []
    trs: list[StreamFrame] = []
    for i, (tool, args, pid, result) in enumerate(calls):
        tcs.append(
            StreamFrame.tool_call(
                frame_id=ids.new_id(),
                sequence=0,
                tool_name=tool,
                arguments=args,
                tool_call_id=pid,
                lead_in=lead_in if i == 0 else None,
                round_index=round_index,
            )
        )
        trs.append(
            StreamFrame.tool_result(
                frame_id=ids.new_id(),
                sequence=0,
                tool_name=tool,
                result=result,
                tool_call_id=pid,
                round_index=round_index,
            )
        )
    return tcs, trs


def _live_wire(
    rounds: list[tuple[list[StreamFrame], list[StreamFrame], str | None]],
) -> list[dict[str, Any]]:
    """Mimic ``StreamChatUseCase._append_tool_round`` for every round."""
    wire: list[dict[str, Any]] = []
    for tcs, trs, assistant_text in rounds:
        metas: list[tuple[str, dict[str, Any], str]] = []
        texts: list[str] = []
        for i, tc in enumerate(tcs):
            call_id = tc.payload.get("tool_call_id") or f"fu_{tc.frame_id}"
            metas.append(
                (tc.payload["tool_name"], tc.payload["arguments"], call_id)
            )
            texts.append(str(trs[i].payload.get("result", "")))
        wire.append(
            {
                "role": "assistant",
                "content": (assistant_text or None),
                "tool_calls": build_assistant_tool_calls_block(metas),
            }
        )
        wire.extend(build_tool_reply_blocks(metas, texts))
    return wire


def _persist_and_rebuild(
    ids: _Ids,
    rounds: list[tuple[list[StreamFrame], list[StreamFrame], str | None]],
) -> list[dict[str, Any]]:
    conv = _Conv()
    all_tc = [f for tcs, _, _ in rounds for f in tcs]
    all_tr = [f for _, trs, _ in rounds for f in trs]
    build_tool_call_message(
        ids,
        now=_NOW,
        user_msg=_user(ids),
        conv=conv,
        tc_frames=all_tc,
        tr_frames=all_tr,
    )
    return rebuild_history_wire_messages(tuple(conv.messages))


def _bytes(wire: list[dict[str, Any]]) -> str:
    return json.dumps(wire, ensure_ascii=False, sort_keys=False)


def _scenario(ids: _Ids):
    r0 = _round(
        ids, 0,
        [
            ("read", {"path": "a.py"}, "call_abc", "print(1)"),
            ("grep", {"pattern": "x"}, "call_def", "a.py:1:x"),
        ],
        lead_in=None,  # model went straight to tools -> live content None
    )
    r1 = _round(
        ids, 1,
        [("exec", {"command": "true"}, "call_ghi", "")],  # empty output
        lead_in="Running it now.",
    )
    return [
        (*r0, None),
        (*r1, "Running it now."),
    ]


def _scenario_without_provider_ids(ids: _Ids):
    """A provider that sends no tool-call ids at all (ids synthesised)."""
    r0 = _round(
        ids, 0,
        [
            ("read", {"path": "a.py"}, None, "print(1)"),
            ("read", {"path": "b.py"}, None, "print(2)"),
        ],
        lead_in=None,
    )
    r1 = _round(ids, 1, [("exec", {"command": "x"}, None, "")], lead_in=None)
    return [(*r0, None), (*r1, None)]


def test_rebuilt_history_is_byte_identical_to_the_live_wire() -> None:
    ids = _Ids()
    rounds = _scenario(ids)
    assert _bytes(_persist_and_rebuild(ids, rounds)) == _bytes(_live_wire(rounds))


def test_rebuilt_history_matches_when_the_provider_sends_no_ids() -> None:
    ids = _Ids()
    rounds = _scenario_without_provider_ids(ids)
    rebuilt = _persist_and_rebuild(ids, rounds)
    assert _bytes(rebuilt) == _bytes(_live_wire(rounds))
    assert rebuilt[0]["tool_calls"][0]["id"].startswith("fu_")


def test_new_cards_carry_the_provider_call_id() -> None:
    ids = _Ids()
    rounds = _scenario(ids)
    conv = _Conv()
    build_tool_call_message(
        ids,
        now=_NOW,
        user_msg=_user(ids),
        conv=conv,
        tc_frames=[f for tcs, _, _ in rounds for f in tcs],
        tr_frames=[f for _, trs, _ in rounds for f in trs],
    )
    cards = [c for m in conv.messages for c in m.tool_calls]
    assert [c["tool_call_id"] for c in cards[:3]] == ["call_abc", "call_def", "call_ghi"]
    # Display text stays "(no output)"; the wire keeps the real empty string.
    assert cards[2]["output"] == "(no output)"


def _legacy_card(**over: Any) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": "01FRAMEID",
        "tool": "read",
        "args": {"path": "a.py"},
        "status": "done",
        "output": "(no output)",
    }
    card.update(over)
    return card


def _legacy_history(card: dict[str, Any], text: str) -> tuple[Message, ...]:
    return (
        Message(
            id=MessageId.of("m1"),
            role=MessageRole.ASSISTANT,
            content=MessageContent(text=text),
            created_at=_NOW,
            tool_calls=(card,),
        ),
    )


def test_old_cards_without_tool_call_id_rebuild_exactly_as_before() -> None:
    wire = rebuild_history_wire_messages(
        _legacy_history(_legacy_card(), "[tool_calls]")
    )
    assert wire == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "01FRAMEID",
                    "type": "function",
                    "function": {
                        "name": "read",
                        "arguments": json.dumps({"path": "a.py"}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "01FRAMEID", "content": "(no output)"},
    ]


def test_rebuild_is_idempotent_for_new_cards() -> None:
    ids = _Ids()
    rounds = _scenario(ids)
    first = _bytes(_persist_and_rebuild(ids, rounds))
    second = _bytes(_persist_and_rebuild(_Ids(), _scenario(_Ids())))
    assert first == second
