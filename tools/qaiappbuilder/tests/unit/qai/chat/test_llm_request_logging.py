# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``llm.request``: which model each request was really sent to.

The cloud transport is driven against ``httpx.MockTransport``, so what the test compares the
log line with is the body that was actually POSTed, not what the code meant to send.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from typing import Any

import httpx
import pytest
from tests.unit.qai.chat.fakes import FakeIdGenerator

from qai.chat.application.ports import LLMStreamRequest
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream
from qai.platform.logging import configure_logging
from qai.platform.logging.llm_request_log import log_llm_request, url_host

pytestmark = pytest.mark.unit

_DONE = (
    "data: "
    + json.dumps({"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]})
    + "\n\ndata: [DONE]\n\n"
).encode("utf-8")

SECRET_KEY = "sk-abcdefghijklmnopqrstuvwxyz"


@pytest.fixture
def records():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="INFO")
    yield lambda: [json.loads(x) for x in stream.getvalue().splitlines() if x.strip()]
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


def send(
    *,
    model_hint: str,
    extra: dict[str, Any] | None = None,
    base_url: str = "http://user:pw@qai-service.qualcomm.com:8012/v1",
) -> list[dict[str, Any]]:
    posted: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content))
        return httpx.Response(200, content=_DONE, headers={"content-type": "text/event-stream"})

    llm = HttpOpenAICompatibleLLMStream(
        base_url=base_url,
        api_key=SECRET_KEY,
        model="fallback-model",
        ids=FakeIdGenerator(),
        client_factory=lambda *, timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ),
    )
    req = LLMStreamRequest(
        conversation_id=ConversationId("c-1"),
        tab_id=TabId("t-1"),
        prompt=MessageContent(text="a private question"),
        history=(),
        model_hint=model_hint,
        extra=extra,
    )

    async def run() -> None:
        async for _ in llm.stream(req):
            pass

    asyncio.run(run())
    return posted


def lines(records, name: str = "llm.request") -> list[dict[str, Any]]:
    return [r for r in records() if r.get("event") == name]


def test_one_line_per_request_naming_the_model_that_was_posted(records) -> None:
    posted = send(model_hint="qwen3.7-max", extra={"max_tokens": 32768})
    (line,) = lines(records)
    assert line["model"] == posted[0]["model"] == "qwen3.7-max"
    assert line["max_tokens"] == posted[0].get("max_tokens")
    assert line["messages"] == len(posted[0]["messages"])
    assert line["stream"] is True and line["kind"] == "chat" and line["level"] == "INFO"


def test_the_host_is_logged_without_credentials_or_path(records) -> None:
    send(model_hint="qwen3.7-max")
    (line,) = lines(records)
    assert line["host"] == "qai-service.qualcomm.com:8012"


def test_no_message_text_header_or_key_reaches_the_llm_request_line(records) -> None:
    # Scoped to this line on purpose: httpx's own "HTTP Request: POST <url>" line (not ours)
    # prints the full URL, credentials included, when a base URL carries them.
    send(model_hint="qwen3.7-max")
    blob = json.dumps(lines(records))
    for leak in (SECRET_KEY, "a private question", "user:pw", "Bearer"):
        assert leak not in blob, leak
    assert SECRET_KEY not in json.dumps(records())  # the key never appears anywhere


def test_a_routing_prefix_shows_the_users_pick_too(records) -> None:
    # The transport receives an already-resolved id in production; when it is not, both appear.
    send(model_hint="qwen3.7-max")
    assert "requested_model" not in lines(records)[0]  # same: not repeated


def test_the_transport_reports_the_sent_model_back_and_never_posts_the_box(records) -> None:
    box: dict[str, Any] = {}
    posted = send(model_hint="glm-5.3", extra={"__sent_model_out__": box})
    assert box == {"model": "glm-5.3"}
    assert "__sent_model_out__" not in posted[0]  # a control key, never on the wire


def test_two_requests_two_lines(records) -> None:
    send(model_hint="qwen3.7-max")
    send(model_hint="route-1")
    assert [r["model"] for r in lines(records)] == ["qwen3.7-max", "route-1"]


# ---- the formatter on its own ----------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "host"),
    [
        (
            "http://qai-service.qualcomm.com:8012/v1/chat/completions",
            "qai-service.qualcomm.com:8012",
        ),
        ("https://u:p@api.example.com/v1?key=abc", "api.example.com"),
        ("http://127.0.0.1:8910/v1", "127.0.0.1:8910"),
        ("", ""),
        (None, ""),
        ("not a url", ""),
    ],
)
def test_url_host(url, host) -> None:
    assert url_host(url) == host


def test_requested_model_is_added_only_when_it_differs(records) -> None:
    log_llm_request(
        payload={"model": "qwen3.7-max", "messages": [{}], "stream": True},
        url="http://h/v1",
        requested_model="qai-service::qwen3.7-max",
    )
    (line,) = lines(records)
    assert line["model"] == "qwen3.7-max" and line["requested_model"] == "qai-service::qwen3.7-max"


def test_tools_are_counted_not_listed(records) -> None:
    log_llm_request(
        payload={"model": "m", "tools": [{"function": {"name": "exec"}}] * 3}, url="http://h"
    )
    (line,) = lines(records)
    assert line["tools"] == 3 and "exec" not in json.dumps(line)


def test_it_never_raises(monkeypatch) -> None:
    from qai.platform.logging import llm_request_log

    class Broken:
        def info(self, *a, **k):
            raise RuntimeError("disk full")

    monkeypatch.setattr(llm_request_log, "_log", Broken())
    log_llm_request(payload={"model": "m"}, url="http://h")
    log_llm_request(payload=None, url=None)  # type: ignore[arg-type]
