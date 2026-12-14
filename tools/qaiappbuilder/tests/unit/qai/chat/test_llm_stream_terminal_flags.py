# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""END-frame ``truncated`` / ``truncation_cause`` tagging in ``llm_stream``.

A reply that the upstream cut off (connection dropped after content, or a
clean close with neither ``[DONE]`` nor any ``finish_reason``) must not look
identical to a reply the model finished.  It keeps ``reason="completed"`` (the
partial text stays) but the END carries ``truncated=True`` plus a
``truncation_cause`` that is NOT ``"length"``, so the orchestration layer does
not auto-continue it as if the model had hit ``max_tokens``.

A mock ``httpx`` transport stands in for the provider (same pattern as
``test_llm_stream_tool_truncation_retry.py``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
from tests.unit.qai.chat.fakes import FakeIdGenerator

from qai.chat.application.ports import LLMStreamRequest
from qai.chat.application.use_cases._streaming_helpers import (
    is_length_truncation,
)
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.stream_frame import StreamFrameType
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream


def _line(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _text_event(text: str) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}


def _finish_event(reason: str) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}


def _body(*, finish: str | None, done: bool) -> bytes:
    body = _line(_text_event("hello world"))
    if finish is not None:
        body += _line(_finish_event(finish))
    if done:
        body += "data: [DONE]\n\n"
    return body.encode("utf-8")


class _InterruptedBody(httpx.AsyncByteStream):
    """Yields one content chunk, then the peer closes non-conformantly."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield _line(_text_event("partial answer")).encode("utf-8")
        raise httpx.RemoteProtocolError("peer closed connection")


def _run(content: bytes | httpx.AsyncByteStream) -> list[Any]:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"content-type": "text/event-stream"}
        if isinstance(content, bytes):
            return httpx.Response(200, content=content, headers=headers)
        return httpx.Response(200, stream=content, headers=headers)

    def client_factory(*, timeout: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    stream = HttpOpenAICompatibleLLMStream(
        base_url="http://llm.test/v1",
        api_key="k",
        model="qwen3.7-max",
        ids=FakeIdGenerator(),
        client_factory=client_factory,
    )
    request = LLMStreamRequest(
        conversation_id=ConversationId("c-1"),
        tab_id=TabId("t-1"),
        prompt=MessageContent(text="hi"),
        history=(),
        model_hint="qwen3.7-max",
        extra={},
    )

    async def collect() -> list[Any]:
        return [f async for f in stream.stream(request)]

    return asyncio.run(collect())


def _end_payload(frames: list[Any]) -> dict[str, Any]:
    ends = [f for f in frames if f.frame_type is StreamFrameType.END]
    assert len(ends) == 1
    assert frames[-1] is ends[0]
    return dict(ends[0].payload)


def test_done_without_finish_reason_is_not_flagged() -> None:
    payload = _end_payload(_run(_body(finish=None, done=True)))
    assert payload["reason"] == "completed"
    assert "truncated" not in payload
    assert "truncation_cause" not in payload


def test_finish_reason_stop_without_done_is_not_flagged() -> None:
    payload = _end_payload(_run(_body(finish="stop", done=False)))
    assert payload["reason"] == "completed"
    assert "truncated" not in payload
    assert "truncation_cause" not in payload


def test_no_done_and_no_finish_reason_flags_no_terminal_frame() -> None:
    payload = _end_payload(_run(_body(finish=None, done=False)))
    assert payload["reason"] == "completed"
    assert payload["truncated"] is True
    assert payload["truncation_cause"] == "no_terminal_frame"
    assert not is_length_truncation(payload)


def test_protocol_error_after_content_flags_stream_interrupted() -> None:
    frames = _run(_InterruptedBody())
    assert not any(f.frame_type is StreamFrameType.ERROR for f in frames)
    texts = [f.payload.get("text") for f in frames if f.frame_type is StreamFrameType.CHUNK]
    assert "partial answer" in texts
    payload = _end_payload(frames)
    assert payload["reason"] == "completed"
    assert payload["truncated"] is True
    assert payload["truncation_cause"] == "stream_interrupted"
    assert not is_length_truncation(payload)


def test_finish_reason_length_flags_length_cause() -> None:
    payload = _end_payload(_run(_body(finish="length", done=True)))
    assert payload["reason"] == "completed"
    assert payload["truncated"] is True
    assert payload["truncation_cause"] == "length"
    assert is_length_truncation(payload)


def test_is_length_truncation_cases() -> None:
    assert is_length_truncation({"truncated": True})
    assert is_length_truncation({"truncated": True, "truncation_cause": None})
    assert is_length_truncation({"truncated": True, "truncation_cause": "length"})
    assert not is_length_truncation({"truncated": True, "truncation_cause": "stream_interrupted"})
    assert not is_length_truncation({"truncated": True, "truncation_cause": "no_terminal_frame"})
    assert not is_length_truncation({"truncated": False, "truncation_cause": "length"})
    assert not is_length_truncation({"reason": "completed"})
    assert not is_length_truncation({})
    assert not is_length_truncation(None)
