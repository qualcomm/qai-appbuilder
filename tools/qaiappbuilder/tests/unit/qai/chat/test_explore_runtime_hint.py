# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""A read-only ``explore`` sub-agent must not be handed a task that needs a runtime.

Field bug: the main agent started two ``explore`` sub-agents whose task said
"use the browser tool to open the page and test it". ``explore`` has no
``browser`` and no ``exec`` (read/glob/grep/ast_grep/list/web_fetch only), so
both could only read the source and reported "no browser tool available" after
spending a full run (~111k tokens). The ``agent`` tool description now says what
each type can and cannot do, and the spawn acknowledgement carries a soft hint
when an ``explore`` task asks for something that needs to run a page / program.
"""

from __future__ import annotations

import inspect

import pytest
from tests.unit.qai.chat.test_round_open_notice_fold import _Harness

from qai.chat.adapters import sub_agent_tool_handler as _wait_handler
from qai.chat.adapters.sub_agent_tool_handler import SUB_AGENT_TOOL_SCHEMA
from qai.chat.application.use_cases._turn_notices import explore_needs_runtime_hint
from qai.chat.application.use_cases.streaming import (
    AsyncioStreamAbortHandle,
    StreamChatUseCase,
    _agent_tool_schema,
)
from qai.chat.domain.agent_profile import EXPLORE, GENERAL
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.sub_agent_spawn_request import SubAgentHandle

pytestmark = pytest.mark.unit


def _type_description() -> str:
    props = _agent_tool_schema()["function"]["parameters"]["properties"]
    return props["subagent_type"]["description"]


# ── the description tells the truth about both profiles ──


def test_description_says_explore_has_no_browser_or_exec_and_general_has_both() -> None:
    text = _type_description()
    explore_part = text.split("'explore'")[1]
    assert "NO browser" in explore_part and "NO exec" in explore_part
    general_part = text.split("'explore'")[0]
    assert "browser" in general_part and "exec" in general_part
    assert "Use 'general'" in text


def test_description_matches_the_real_profiles() -> None:
    """If a profile's tools change, this description must be revisited."""
    assert "browser" not in (EXPLORE.allowed_tools or frozenset())
    assert "exec" not in (EXPLORE.allowed_tools or frozenset())
    assert GENERAL.allowed_tools is None  # unrestricted: browser / exec available
    for name in EXPLORE.allowed_tools or ():
        assert name in _type_description() or name in {"ast_grep", "list"}


# ── the soft hint ──


@pytest.mark.parametrize(
    "task",
    [
        "\u7528 browser \u5de5\u5177\u6253\u5f00\u9875\u9762\u6d4b\u8bd5",
        "\u8bf7\u7528\u6d4f\u89c8\u5668\u5b9e\u9645\u6253\u5f00\u5e76\u9a8c\u8bc1",
        "\u5728\u5b9e\u673a\u4e0a\u8dd1\u4e00\u904d",
        "Open it with playwright and click through",
        "Please ACTUALLY RUN the page and report",
        "write an e2e test",
    ],
)
def test_explore_with_a_runtime_task_gets_a_hint(task: str) -> None:
    hint = explore_needs_runtime_hint("explore", task)
    assert hint is not None
    assert "'explore'" in hint and "NO browser" in hint
    assert "'general'" in hint and "sub_agent action=stop" in hint


@pytest.mark.parametrize(
    "task",
    [
        "Find where the timer is started and summarise the flow",
        "\u9605\u8bfb index.html \u5e76\u5217\u51fa\u53ef\u80fd\u7684\u903b\u8f91\u9519\u8bef",
        "",
    ],
)
def test_explore_with_a_read_only_task_gets_no_hint(task: str) -> None:
    assert explore_needs_runtime_hint("explore", task) is None


def test_general_never_gets_the_hint() -> None:
    assert explore_needs_runtime_hint("general", "open it in the browser") is None
    assert explore_needs_runtime_hint("", "open it in the browser") is None


# ── the acknowledgement the model reads ──


def test_ack_carries_the_hint_inside_the_bracket_and_stays_unchanged_without_it() -> None:
    handle = SubAgentHandle(subagent_id="sa1", job_id="j1")
    plain = StreamChatUseCase._render_spawn_ack(handle)
    assert plain.endswith('sub_agent(action="wait", id="sa1").]')
    assert "NOTE" not in plain
    hint = explore_needs_runtime_hint("explore", "open it in the browser")
    hinted = StreamChatUseCase._render_spawn_ack(handle, hint=hint)
    assert hinted.startswith(plain[:-1])  # same body, extended
    assert hinted.endswith("has browser and exec.]")
    assert hinted.count("]") == 1  # still one bracket


# ── through the real spawn path ──


class _StubBridge:
    async def spawn(self, **kwargs):
        return SubAgentHandle(subagent_id="sa-9", job_id="j-9")


async def _spawn_result(agent_type: str, prompt: str) -> str:
    h = _Harness()
    await h.setup()
    uc = h.use_case(object())
    uc._sub_agent_bridge = _StubBridge()
    frame = StreamFrame.tool_call(
        frame_id="tc-1",
        sequence=0,
        tool_name="agent",
        arguments={"name": "t", "subagent_type": agent_type, "prompt": prompt},
    )
    results: list[dict] = []
    handle = AsyncioStreamAbortHandle()
    async for _ in uc._dispatch_agent_calls_streaming(
        tab=h.tab,
        conv=h.conv,
        agent_tc_frames=[frame],
        handle=handle,
        request=type("R", (), {"extra": {}, "model_hint": "claude-sonnet-4"})(),
        tool_results=results,
        seq_start=1,
    ):
        pass
    assert len(results) == 1 and results[0]["ok"] is True
    return results[0]["result"]


@pytest.mark.asyncio
async def test_spawn_result_the_model_reads_carries_the_hint_for_explore() -> None:
    text = await _spawn_result("explore", "open it in the browser and test")
    assert text.startswith("[Started sub-agent sa-9.") and text.endswith("]")
    assert "NO browser and NO exec" in text and "'general'" in text


@pytest.mark.asyncio
async def test_spawn_result_has_no_hint_for_general_or_a_read_only_task() -> None:
    assert "NOTE" not in await _spawn_result("general", "open it in the browser and test")
    assert "NOTE" not in await _spawn_result("explore", "list the files under src")


# -- the agent tool description: when to wait, and re-test via resume -------------


def _agent_description() -> str:
    return _agent_tool_schema()["function"]["description"]


def test_description_tells_the_model_to_resume_for_a_retest_and_verify_only_the_change() -> None:
    text = _agent_description()
    assert "resume_subagent_id" in text
    assert "RE-TEST" in text and "ONLY what changed" in text
    assert "not to repeat checks that already passed" in text
    props = _agent_tool_schema()["function"]["parameters"]["properties"]
    assert "re-test" in props["resume_subagent_id"]["description"]
    assert "what changed" in props["resume_subagent_id"]["description"]


def test_description_and_wait_text_agree_on_waiting() -> None:
    """The agent tool says "wait if you depend on it"; wait says "do not loop"."""
    agent = _agent_description()
    assert "timeout_s=120" in agent and "settled=false" in agent
    assert "do not wait again" in agent
    wait_doc = SUB_AGENT_TOOL_SCHEMA["function"]["description"]
    assert "next step depends on the result" in wait_doc
    # neither tells the model "ONLY wait when blocked with nothing else to do"
    assert "genuinely blocked" not in agent and "genuinely blocked" not in wait_doc
    assert "End your turn" not in wait_doc


def test_wait_timeout_results_let_the_model_finish_honestly() -> None:
    src = inspect.getsource(_wait_handler.SubAgentToolHandler)
    assert src.count("End your turn instead of waiting again") == 0
    assert src.count("say plainly that") >= 2  # wait + wait_any timeout texts
