# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Cloud requests never carry temperature / top_p; Qwen thinking can be switched off per model.

- ``HttpOpenAICompatibleLLMStream`` drops temperature / top_p for cloud models (whatever the request or the
  model params say) and keeps them for local models; max_tokens is unaffected.
- ``params.thinking.enabled: false`` on a Qwen3 hybrid model makes the routing layer set ``__thinking_off__``;
  the transport then sends ``enable_thinking: false`` (the prompt is never touched). Verified against
  qai-service: that field disables reasoning, the ``/no_think`` soft switch did not.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from qai.chat.application.ports import LLMStreamRequest
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.infrastructure.llm_stream import (
    THINKING_OFF_FIELD,
    HttpOpenAICompatibleLLMStream,
)
from qai.chat.infrastructure.provider_routing_stream import (
    _qwen_thinking_disabled,
    is_qwen_thinking_switchable,
)
from tests.unit.qai.chat.fakes import FakeIdGenerator

pytestmark = pytest.mark.unit

_DONE = (
    "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]})
    + "\n\ndata: [DONE]\n\n"
).encode("utf-8")


def _send(extra: dict[str, Any], model: str = "qwen3.7-max", text: str = "hello") -> dict[str, Any]:
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, content=_DONE, headers={"content-type": "text/event-stream"})

    stream = HttpOpenAICompatibleLLMStream(
        base_url="http://llm.test/v1",
        api_key="k",
        model=model,
        ids=FakeIdGenerator(),
        client_factory=lambda *, timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    request = LLMStreamRequest(
        conversation_id=ConversationId("c-1"),
        tab_id=TabId("t-1"),
        prompt=MessageContent(text=text),
        history=(),
        model_hint=model,
        extra=extra,
    )

    async def run() -> None:
        async for _ in stream.stream(request):
            pass

    asyncio.run(run())
    assert len(payloads) == 1
    return payloads[0]


def _last_user(payload: dict[str, Any]) -> Any:
    return [m for m in payload["messages"] if m.get("role") == "user"][-1]["content"]


# ── temperature / top_p ──────────────────────────────────────────────────────


def test_cloud_request_never_carries_temperature_or_top_p() -> None:
    p = _send({"temperature": 0.3, "top_p": 0.9, "max_tokens": 4096})
    assert "temperature" not in p and "top_p" not in p
    assert p["max_tokens"] == 4096


def test_explicitly_supported_params_are_still_not_sent_to_cloud() -> None:
    params = {"temperature": {"supported": True}, "top_p": {"supported": True}}
    p = _send({"temperature": 0.3, "top_p": 0.9, "__model_params__": params})
    assert "temperature" not in p and "top_p" not in p


def test_local_models_keep_temperature_and_top_p() -> None:
    p = _send({"temperature": 0.3, "top_p": 0.9, "__is_local_model__": True})
    assert p["temperature"] == 0.3 and p["top_p"] == 0.9


# ── thinking off ────────────────────────────────────────────────────────────


def test_thinking_off_flag_sends_enable_thinking_false_and_leaves_the_prompt() -> None:
    p = _send({"__thinking_off__": True}, text="explain NPUs")
    assert p[THINKING_OFF_FIELD] is False
    assert _last_user(p) == "explain NPUs"  # no soft switch text in the prompt
    assert not any(k.startswith("__") for k in p)


def test_thinking_off_cannot_be_overridden_by_extra() -> None:
    p = _send({"__thinking_off__": True, "enable_thinking": True})
    assert p[THINKING_OFF_FIELD] is False


def test_without_the_flag_no_thinking_field_is_sent() -> None:
    p = _send({}, text="explain NPUs")
    assert THINKING_OFF_FIELD not in p
    assert _last_user(p) == "explain NPUs"


# ── which models / which config ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "ids,expected",
    [
        (("qai-service::qwen3.7-max", "qwen3.7-max"), True),
        (("dashscope::qwen-plus", None), True),
        (("my-model", "Qwen3-235B-A22B"), True),  # wire id decides too
        (("qwq-32b", None), False),  # thinking-only
        (("qwen3-235b-a22b-thinking-2507", None), False),  # thinking-only variant
        (("qai-service::route-1", "route-1"), False),
        (("deepseek-chat", None), False),
    ],
)
def test_switchable_models(ids: tuple[str | None, ...], expected: bool) -> None:
    assert is_qwen_thinking_switchable(*ids) is expected


def test_only_an_explicit_false_disables_thinking() -> None:
    off = {"thinking": {"enabled": False}}
    assert _qwen_thinking_disabled(off, "qwen3.7-max") is True
    assert _qwen_thinking_disabled({"thinking": {"enabled": True}}, "qwen3.7-max") is False
    assert _qwen_thinking_disabled(None, "qwen3.7-max") is False  # default: thinking on
    assert _qwen_thinking_disabled({}, "qwen3.7-max") is False
    assert _qwen_thinking_disabled(off, "deepseek-chat") is False  # not a Qwen model
    assert _qwen_thinking_disabled(off, "qwq-32b") is False  # cannot be switched off


# ── routing layer → wire (end to end) ───────────────────────────────────────


def _route(model_id: str, params: dict[str, Any] | None, text: str = "hello") -> dict[str, Any]:
    from qai.chat.application.ports import ResolvedModel
    from qai.chat.infrastructure.provider_routing_stream import ProviderRoutingLLMStream

    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, content=_DONE, headers={"content-type": "text/event-stream"})

    def client_factory(*, timeout: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    class _Resolver:
        async def resolve(self, hint: str | None) -> ResolvedModel:
            return ResolvedModel(base_url="http://llm.test/v1", api_key="k", model_id=model_id, params=params)

    default = HttpOpenAICompatibleLLMStream(
        base_url="", api_key=None, model="", ids=FakeIdGenerator(), client_factory=client_factory
    )
    routing = ProviderRoutingLLMStream(
        default_stream=default, model_resolver=_Resolver(), ids=FakeIdGenerator(), client_factory=client_factory
    )
    request = LLMStreamRequest(
        conversation_id=ConversationId("c-1"),
        tab_id=TabId("t-1"),
        prompt=MessageContent(text=text),
        history=(),
        model_hint=model_id,
        extra={"temperature": 0.3},
    )

    async def run() -> None:
        async for _ in routing.stream(request):
            pass

    asyncio.run(run())
    assert len(payloads) == 1
    return payloads[0]


def test_routing_thinking_off_reaches_the_wire_as_enable_thinking_false() -> None:
    p = _route("qai-service::qwen3.7-max", {"thinking": {"enabled": False}}, text="hi")
    assert p[THINKING_OFF_FIELD] is False
    assert _last_user(p) == "hi"
    assert "temperature" not in p and "top_p" not in p  # family defaults are not sent either


def test_routing_thinking_default_on_and_non_qwen_untouched() -> None:
    assert THINKING_OFF_FIELD not in _route("qai-service::qwen3.7-max", None)
    assert THINKING_OFF_FIELD not in _route("qai-service::deepseek-v3", {"thinking": {"enabled": False}})
