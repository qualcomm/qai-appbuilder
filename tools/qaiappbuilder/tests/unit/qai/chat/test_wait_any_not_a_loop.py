# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Collecting sub-agents with ``wait_any`` is not "the same call again".

Field bug: a main agent that started three sub-agents and collected them with
``sub_agent(action="wait_any")`` made three byte-identical calls - each answered
with a DIFFERENT sub-agent. The no-progress breaker compares tool name + args
only, so on the third it declared the turn stuck and ended it; that call's result
never landed, the history kept a tool call with no result (``tool_calls_dropped``)
and a follow-up turn had to finish the job.

``wait_any`` carries no id, so its arguments say nothing about progress; it is left
out of the signature. Everything else - including ``wait`` on ONE id that keeps
not settling, which IS a loop - is still compared as before.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.application.use_cases.streaming import _tool_calls_signature

pytestmark = pytest.mark.unit


def _frame(tool: str, **args: Any) -> Any:
    return SimpleNamespace(payload={"tool_name": tool, "arguments": args})


def test_wait_any_is_never_counted_as_a_repeat() -> None:
    assert _tool_calls_signature([_frame("sub_agent", action="wait_any", timeout_s=120)]) == ""


def test_three_identical_wait_any_rounds_never_trip_the_breaker() -> None:
    """The breaker counts consecutive equal non-empty signatures; empty never counts."""
    sigs = [_tool_calls_signature([_frame("sub_agent", action="wait_any", timeout_s=120)]) for _ in range(5)]
    assert set(sigs) == {""}


def test_the_action_is_matched_case_insensitively() -> None:
    assert _tool_calls_signature([_frame("sub_agent", action=" Wait_Any ")]) == ""


def test_also_read_from_the_alternate_args_key() -> None:
    fr = SimpleNamespace(payload={"tool_name": "sub_agent", "args": {"action": "wait_any"}})
    assert _tool_calls_signature([fr]) == ""


def test_a_wait_on_one_id_is_still_compared() -> None:
    """Asking again for the SAME sub-agent that has not settled is a real loop."""
    a = _tool_calls_signature([_frame("sub_agent", action="wait", id="SA1", timeout_s=120)])
    b = _tool_calls_signature([_frame("sub_agent", action="wait", id="SA1", timeout_s=120)])
    assert a != "" and a == b


def test_waits_on_different_ids_differ() -> None:
    a = _tool_calls_signature([_frame("sub_agent", action="wait", id="SA1")])
    b = _tool_calls_signature([_frame("sub_agent", action="wait", id="SA2")])
    assert a != b


def test_other_sub_agent_actions_are_still_compared() -> None:
    for action in ("list", "status", "inspect", "stop"):
        sig = _tool_calls_signature([_frame("sub_agent", action=action, id="SA1")])
        assert sig != "", action


def test_other_tools_are_unaffected() -> None:
    sig = _tool_calls_signature([_frame("read", path="a.txt")])
    assert sig != "" and sig == _tool_calls_signature([_frame("read", path="a.txt")])


def test_a_mixed_round_containing_wait_any_is_not_counted_either() -> None:
    """One wait_any in a batch makes the round's outcome unpredictable from its args."""
    sig = _tool_calls_signature([
        _frame("read", path="a.txt"),
        _frame("sub_agent", action="wait_any"),
    ])
    assert sig == ""


def test_an_empty_batch_is_still_empty() -> None:
    assert _tool_calls_signature([]) == ""


def test_a_non_dict_arguments_payload_does_not_raise() -> None:
    fr = SimpleNamespace(payload={"tool_name": "sub_agent", "arguments": "wait_any"})
    assert _tool_calls_signature([fr]) != ""


def test_another_tool_with_the_same_action_name_is_still_compared() -> None:
    """Only ``sub_agent`` has a wait_any; a different tool's argument is just an argument."""
    sig = _tool_calls_signature([_frame("background_process", action="wait_any")])
    assert sig != ""
