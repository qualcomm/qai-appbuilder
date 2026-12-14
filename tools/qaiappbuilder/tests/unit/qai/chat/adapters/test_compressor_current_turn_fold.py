# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Compaction folds the CURRENT turn instead of erasing it.

Field bug: an SDK caller ran a whole investigation as ONE user message
followed by hundreds of MCP tool rounds. Each mid-turn compaction stripped
every tool call of that turn (Phase 3) - and Phase 4 could drop the user
message too - so the model forgot its work every ~4 rounds and restarted
the workflow from step 1 (120 compactions = 120 restarts).

Now the newest rounds stay verbatim, older rounds become a progress log on
the user message, the log accumulates across compactions, and the current
turn is never dropped.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from qai.chat.adapters.context_compressor import (
    _FOLD_MARKER,
    _FOLD_MAX_CHARS,
    ThreeLevelContextCompressor,
)

pytestmark = pytest.mark.unit

TASK = "Analyse case 0001. Step 1: read_caseinfo. Step 2: find_logs. " + "x" * 20_000
WINDOW = 40_000  # tokens; target = 0.35 * WINDOW = 14_000 tokens (~56k bytes)


def _round(i: int, *, note: str = "", size: int = 8_000) -> list[dict[str, Any]]:
    call_id = f"call-{i}"
    body = f"match {i}: " + "log line " * (size // 9)
    if i % 2 == 0:
        body += f"\n---\n[full_output_saved] path=C:/data/tool_results/grep_{i}.txt"
    return [
        {
            "role": "assistant",
            "content": note,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "caseflow__log_grep",
                        "arguments": json.dumps({"pattern": f"xlna_{i}", "file": "fw.txt"}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": call_id, "content": body},
    ]


def _single_turn_wire(rounds: int, **kw: Any) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = [
        {"role": "system", "content": "You are a log-analysis agent."},
        {"role": "user", "content": TASK},
    ]
    for i in range(rounds):
        wire.extend(_round(i, note="Key finding: vote stays at 3" if i == 3 else "", **kw))
    return wire


def _compress(wire: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return asyncio.run(
        ThreeLevelContextCompressor().compress(
            wire, budget_tokens=WINDOW, target_window_ratio=0.35, protect_ratio=0.35
        )
    )


def _user_text(out: list[dict[str, Any]]) -> str:
    users = [m for m in out if m["role"] == "user"]
    assert len(users) == 1, "the turn must stay ONE user message (a 2nd would start a new turn)"
    return users[0]["content"]


def _assert_pairing(out: list[dict[str, Any]]) -> None:
    announced = {
        c["id"] for m in out if m["role"] == "assistant" for c in (m.get("tool_calls") or [])
    }
    answered = {m["tool_call_id"] for m in out if m["role"] == "tool"}
    assert announced == answered


def test_current_turn_keeps_task_recent_rounds_and_a_progress_log() -> None:
    out = _compress(_single_turn_wire(30))
    text = _user_text(out)
    assert text.startswith("Analyse case 0001")  # the task survives
    assert _FOLD_MARKER in text
    assert "caseflow__log_grep(" in text and "xlna_0" in text  # oldest call logged
    assert "full output: C:/data/tool_results/grep_0.txt" in text
    assert "note: Key finding: vote stays at 3" in text  # the model's own conclusion
    kept_calls = [m for m in out if m["role"] == "tool"]
    assert kept_calls and kept_calls[-1]["tool_call_id"] == "call-29"  # newest verbatim
    assert "xlna_29" not in text  # ...and not duplicated in the log
    _assert_pairing(out)


def test_every_round_is_either_kept_or_logged() -> None:
    out = _compress(_single_turn_wire(30))
    text = _user_text(out)
    kept = {m["tool_call_id"] for m in out if m["role"] == "tool"}
    for i in range(30):
        assert f"call-{i}" in kept or f'"xlna_{i}"' in text, f"round {i} vanished"


def test_log_accumulates_across_compactions_and_stays_bounded() -> None:
    first = _compress(_single_turn_wire(30))
    # The turn goes on: 30 more rounds on top of the compacted wire.
    second_in = list(first) + [m for i in range(30, 60) for m in _round(i)]
    second = _compress(second_in)
    text = _user_text(second)
    assert text.count(_FOLD_MARKER) == 1  # extended, not duplicated
    assert '"xlna_31"' in text  # new entries appended
    block = text[text.index(_FOLD_MARKER):]
    assert len(block) < _FOLD_MAX_CHARS + 1_000  # cap (+ header / intro)
    _assert_pairing(second)


def test_huge_history_never_drops_the_current_turn() -> None:
    # Far over target even with a single kept round: the old Phase 4 dropped
    # the user message here and left an empty wire.
    out = _compress(_single_turn_wire(40, size=60_000))
    text = _user_text(out)
    assert text.startswith("Analyse case 0001")
    assert any(m["role"] == "tool" for m in out)  # the newest round stays
    _assert_pairing(out)


def test_older_turns_are_still_stripped_as_before() -> None:
    wire: list[dict[str, Any]] = [{"role": "system", "content": "sys"}]
    for t in range(3):
        wire.append({"role": "user", "content": f"old question {t}"})
        for i in range(10):
            wire.extend(_round(100 * t + i))
        wire.append({"role": "assistant", "content": f"answer {t}"})
    wire.append({"role": "user", "content": "current question"})
    wire.extend(_round(999))
    out = _compress(wire)
    users = [m["content"] for m in out if m["role"] == "user"]
    assert users[-1] == "current question"  # small current turn: untouched
    assert not any(_FOLD_MARKER in u for u in users)
    _assert_pairing(out)


def test_wire_under_target_is_untouched() -> None:
    wire = _single_turn_wire(2, size=500)
    out = _compress(wire)
    assert out == wire
