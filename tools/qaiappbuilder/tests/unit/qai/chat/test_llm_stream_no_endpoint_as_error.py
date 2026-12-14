# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""No LLM endpoint: a sub-agent gets an ERROR frame, the main agent keeps the notice.

With no ``base_url`` the stream used to answer every caller with the text
``[no LLM endpoint configured]``. For a sub-agent that text became its "result",
so the run ended ``done`` / ``outcome=ok`` although nothing ran. A request with the
internal ``__no_endpoint_as_error__`` key now gets ``chat.llm.invalid_base_url``
(not retryable) followed by a failed END; ``AgentToolHandler`` sets that key on
the sub-agent's requests only. The key is adapter-internal and never sent upstream.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.application.ports import (
    LLMStreamRequest,
    ToolInvocationRequest,
    ToolInvocationResult,
)
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.stream_frame import StreamFrame, StreamFrameType
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream
from qai.platform.logging import configure_logging
from tests.unit.qai.chat.fakes import FakeIdGenerator

pytestmark = pytest.mark.unit

_MARKER = "__no_endpoint_as_error__"


def _request(extra: dict[str, Any], model_hint: str | None = "no-such-model") -> LLMStreamRequest:
    return LLMStreamRequest(
        conversation_id=ConversationId("c-1"),
        tab_id=TabId("t-1"),
        prompt=MessageContent(text="hi"),
        history=(),
        model_hint=model_hint,
        extra=extra,
    )


def _collect(stream: HttpOpenAICompatibleLLMStream, request: LLMStreamRequest) -> list[StreamFrame]:
    async def go() -> list[StreamFrame]:
        return [f async for f in stream.stream(request)]

    return asyncio.run(go())


def _offline_stream(base_url: str | None = None) -> HttpOpenAICompatibleLLMStream:
    def no_network(*, timeout: Any) -> httpx.AsyncClient:
        raise AssertionError("no endpoint -> must not open an HTTP client")

    return HttpOpenAICompatibleLLMStream(
        base_url=base_url, api_key=None, model="default-model",
        ids=FakeIdGenerator(), client_factory=no_network,
    )


@pytest.fixture
def log():
    buf = io.StringIO()
    configure_logging(stream=buf, fmt="json", level="INFO")

    def read(event: str) -> list[dict]:
        out = []
        for line in buf.getvalue().splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") == event:
                out.append(rec)
        return out

    yield read
    configure_logging(stream=io.StringIO())


# --- the stream ---------------------------------------------------------------


@pytest.mark.parametrize("base_url", [None, "", "/"])
def test_without_the_marker_the_offline_notice_is_unchanged(base_url, log) -> None:
    frames = _collect(_offline_stream(base_url), _request({}))
    assert [f.frame_type for f in frames] == [StreamFrameType.CHUNK, StreamFrameType.END]
    assert frames[0].payload["text"] == "[no LLM endpoint configured]"
    assert frames[1].payload.get("reason") == "completed"
    assert log("chat.llm.error_frame") == []


@pytest.mark.parametrize("base_url", [None, "", "/"])
def test_with_the_marker_an_error_frame_names_the_model(base_url, log) -> None:
    frames = _collect(_offline_stream(base_url), _request({_MARKER: True}))
    assert [f.frame_type for f in frames] == [StreamFrameType.ERROR, StreamFrameType.END]
    err, end = frames
    assert err.payload["code"] == "chat.llm.invalid_base_url"
    assert err.payload["retryable"] is False
    assert err.payload["model_id"] == "no-such-model"
    assert "'no-such-model'" in err.payload["message"]
    assert end.payload.get("reason") == "failed"
    assert end.sequence == err.sequence + 1
    # never the notice text: that is what turned a failed run into "ok"
    assert not any(f.frame_type == StreamFrameType.CHUNK for f in frames)
    (rec,) = log("chat.llm.error_frame")
    assert rec["level"] == "WARNING"
    assert rec["code"] == "chat.llm.invalid_base_url"


def test_with_the_marker_and_no_model_hint_the_default_model_is_named() -> None:
    frames = _collect(_offline_stream(), _request({_MARKER: True}, model_hint=None))
    assert frames[0].payload["model_id"] == "default-model"
    assert "'default-model'" in frames[0].payload["message"]


@pytest.mark.parametrize("value", [False, 0, None, ""])
def test_a_falsy_marker_keeps_the_notice(value) -> None:
    frames = _collect(_offline_stream(), _request({_MARKER: value}))
    assert frames[0].frame_type == StreamFrameType.CHUNK


def test_the_error_continues_the_frame_sequence_of_a_retry() -> None:
    frames = _collect(_offline_stream(), _request({_MARKER: True, "__start_sequence__": 7}))
    assert [f.sequence for f in frames] == [7, 8]


def test_with_an_endpoint_the_marker_changes_nothing_and_is_not_sent() -> None:
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        body = (
            'data: {"choices":[{"index":0,"delta":{"content":"hello"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    stream = HttpOpenAICompatibleLLMStream(
        base_url="http://llm.test/v1", api_key="k", model="m", ids=FakeIdGenerator(),
        client_factory=lambda *, timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    frames = _collect(stream, _request({_MARKER: True}, model_hint="m"))
    assert StreamFrameType.ERROR not in [f.frame_type for f in frames]
    assert "".join(f.payload.get("text", "") for f in frames if f.frame_type == StreamFrameType.CHUNK) == "hello"
    (payload,) = sent
    assert _MARKER not in payload


# --- who sets the marker -------------------------------------------------------


class _RecordingModel:
    def __init__(self) -> None:
        self.requests: list[LLMStreamRequest] = []

    def stream(self, request: LLMStreamRequest) -> AsyncIterator[StreamFrame]:
        self.requests.append(request)
        return self._frames()

    async def _frames(self) -> AsyncIterator[StreamFrame]:
        yield StreamFrame.chunk(frame_id="c", sequence=0, text="done")
        yield StreamFrame.end(
            frame_id="e", sequence=1,
            usage={"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        )


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return ()


async def test_the_sub_agent_requests_carry_the_marker() -> None:
    model = _RecordingModel()
    handler = AgentToolHandler(llm=model, tool_executor=_Tools())  # type: ignore[arg-type]
    invocation = ToolInvocationRequest(
        tool_name="agent",
        arguments={"description": "task", "subagent_type": "general"},
        conversation_id=ConversationId("conv-1"),
        tab_id=TabId("tab-1"),
    )
    events = [e async for e in handler.iter_events(invocation, model_hint="m", subagent_type="general")]
    assert events[-1]["type"] == "subagent_done"
    assert model.requests
    assert all((r.extra or {}).get(_MARKER) is True for r in model.requests)


async def test_a_sub_agent_without_an_endpoint_ends_in_error_not_ok() -> None:
    """End to end through the real stream: the run must not report the notice as its result."""
    handler = AgentToolHandler(llm=_offline_stream(), tool_executor=_Tools())  # type: ignore[arg-type]
    invocation = ToolInvocationRequest(
        tool_name="agent",
        arguments={"description": "task", "subagent_type": "general"},
        conversation_id=ConversationId("conv-1"),
        tab_id=TabId("tab-1"),
    )
    events = [e async for e in handler.iter_events(invocation, model_hint="no-such-model", subagent_type="general")]
    types = [e["type"] for e in events]
    assert "subagent_error" in types
    err = next(e for e in events if e["type"] == "subagent_error")
    assert "No LLM endpoint is configured for model 'no-such-model'" in str(err.get("message"))
    assert not any("[no LLM endpoint configured]" in str(e.get("result", "")) for e in events)
