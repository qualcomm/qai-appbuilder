# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Gateway 400 "Function tools with reasoning_effort ... set reasoning_effort to 'none'".

The stream learns it from the 400, transparently re-issues the SAME request once with
``reasoning_effort: "none"``, and sends it up front for that model afterwards - so the
user needs no per-model setting.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from qai.chat.application.ports import LLMStreamRequest
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.stream_frame import StreamFrameType
from qai.chat.infrastructure import llm_stream as mod
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream
from tests.unit.qai.chat.fakes import FakeIdGenerator

_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "write",
            "description": "w",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]
_BODY_400 = json.dumps(
    {
        "error": {
            "message": "Azure stream failed to open - Function tools with reasoning_effort are "
            "not supported for gpt-6-luna-2 in /v1/chat/completions. To use function tools, use "
            "/v1/responses or set reasoning_effort to 'none'.",
            "param": "reasoning_effort",
        }
    }
)
_OK = (
    'data: {"choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
    "data: [DONE]\n\n"
).encode()


def _run(statuses: list[int], *, tools: bool = True, extra: dict[str, Any] | None = None):
    payloads: list[dict[str, Any]] = []
    queue = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        if queue.pop(0) == 400:
            return httpx.Response(400, content=_BODY_400.encode())
        return httpx.Response(200, content=_OK, headers={"content-type": "text/event-stream"})

    stream = HttpOpenAICompatibleLLMStream(
        base_url="http://llm.test/v1",
        api_key="k",
        model="azure::gpt-5.6-luna",
        ids=FakeIdGenerator(),
        client_factory=lambda *, timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    ex: dict[str, Any] = dict(extra or {})
    if tools:
        ex["tools_schemas"] = _TOOLS
    request = LLMStreamRequest(
        conversation_id=ConversationId("c"),
        tab_id=TabId("t"),
        prompt=MessageContent(text="hi"),
        history=(),
        model_hint="azure::gpt-5.6-luna",
        extra=ex,
    )

    async def go() -> list[Any]:
        return [f async for f in stream.stream(request)]

    return asyncio.run(go()), payloads


def setup_function() -> None:
    mod._TOOLS_NEED_EFFORT_NONE.clear()


def test_400_is_retried_once_with_effort_none_and_user_sees_no_error() -> None:
    frames, payloads = _run([400, 200])
    assert len(payloads) == 2
    assert "reasoning_effort" not in payloads[0]
    assert payloads[1]["reasoning_effort"] == "none"
    types = [f.frame_type for f in frames]
    assert StreamFrameType.ERROR not in types
    assert types[-1] == StreamFrameType.END


def test_learned_model_sends_effort_none_up_front_next_time() -> None:
    _run([400, 200])
    _, payloads = _run([200])
    assert len(payloads) == 1 and payloads[0]["reasoning_effort"] == "none"


def test_no_infinite_loop_if_none_is_still_rejected() -> None:
    frames, payloads = _run([400, 400])
    assert len(payloads) == 2  # one retry, never a third request
    assert StreamFrameType.ERROR in [f.frame_type for f in frames]


def test_requests_without_tools_are_untouched() -> None:
    _run([400, 200])  # learn
    _, payloads = _run([200], tools=False)
    assert "reasoning_effort" not in payloads[0]


def test_an_explicit_reasoning_effort_is_never_overridden() -> None:
    _run([400, 200])  # learn
    _, payloads = _run([200], extra={"reasoning_effort": "high"})
    assert payloads[0]["reasoning_effort"] == "high"


def test_persisted_param_sends_effort_none_up_front_after_restart() -> None:
    # A fresh process (empty in-memory set) must still send it when the model's saved
    # params carry the flag - no 400 round trip at all.
    mod._TOOLS_NEED_EFFORT_NONE.clear()
    _, payloads = _run([200], extra={"__model_params__": {mod.TOOLS_EFFORT_NONE_PARAM: True}})
    assert len(payloads) == 1 and payloads[0]["reasoning_effort"] == "none"


def test_learning_notifies_the_persist_sink_once_and_sink_errors_are_swallowed() -> None:
    calls: list[int] = []
    _, payloads = _run([400, 200], extra={"__on_effort_none_learned__": lambda: calls.append(1)})
    assert calls == [1] and len(payloads) == 2

    mod._TOOLS_NEED_EFFORT_NONE.clear()

    def boom() -> None:
        raise RuntimeError("db down")

    frames, _ = _run([400, 200], extra={"__on_effort_none_learned__": boom})
    assert StreamFrameType.ERROR not in [f.frame_type for f in frames]
