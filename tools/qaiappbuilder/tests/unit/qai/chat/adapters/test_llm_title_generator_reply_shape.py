# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The title generator logs the SHAPE of the reply (finish_reason, usage, field
lengths) so an empty / late title can be diagnosed from the log alone."""

from __future__ import annotations

import httpx
import pytest

from qai.chat.adapters import llm_title_generator as mod
from qai.chat.adapters.llm_title_generator import HttpLLMTitleGenerator
from qai.chat.application.ports import TitleGenerationRequest


def _generator() -> HttpLLMTitleGenerator:
    return HttpLLMTitleGenerator(base_url="http://example.invalid/v1", api_key="sk-test", model_name="m")


def _patch_transport(monkeypatch: pytest.MonkeyPatch, body: dict) -> None:
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, json=body))
        return real(*args, **kwargs)

    monkeypatch.setattr(mod.httpx, "AsyncClient", factory)


class _Capture:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def info(self, event: str, **kw):
        self.events.append((event, kw))

    warning = info


@pytest.mark.asyncio
async def test_empty_content_logs_finish_reason_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {
        "model": "route-1",
        "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "", "reasoning_content": "think" * 10}}],
        "usage": {"completion_tokens": 30, "total_tokens": 80},
    }
    _patch_transport(monkeypatch, body)
    cap = _Capture()
    monkeypatch.setattr(mod, "_log", cap)

    title = await _generator().generate(TitleGenerationRequest(user_message="hello", timeout_seconds=5.0, model_id=None))

    assert title is None
    shape = dict(cap.events)["chat.title_generator.reply_shape"]
    assert shape["finish_reason"] == "length"
    assert shape["content_len"] == 0
    assert shape["reasoning_len"] == 50
    assert shape["usage"]["completion_tokens"] == 30
    assert "sk-test" not in repr(cap.events)


@pytest.mark.asyncio
async def test_normal_reply_still_returns_title(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_transport(monkeypatch, {"choices": [{"finish_reason": "stop", "message": {"content": "Minesweeper game"}}]})
    monkeypatch.setattr(mod, "_log", _Capture())
    title = await _generator().generate(TitleGenerationRequest(user_message="hello", timeout_seconds=5.0, model_id=None))
    assert title == "Minesweeper game"


def _capture_requests(monkeypatch: pytest.MonkeyPatch, handler) -> list[dict]:
    import json

    seen: list[dict] = []
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        def h(req):
            seen.append(json.loads(req.content))
            return handler(len(seen))

        kwargs["transport"] = httpx.MockTransport(h)
        return real(*args, **kwargs)

    monkeypatch.setattr(mod.httpx, "AsyncClient", factory)
    return seen


def _req() -> TitleGenerationRequest:
    return TitleGenerationRequest(user_message="hello", timeout_seconds=5.0, model_id=None)


def test_reasoning_off_candidates_per_family() -> None:
    c = mod._reasoning_off_candidates
    q = "http://qai-service.qualcomm.com:8012/v1"
    assert c("qwen3.7-max") == [{"enable_thinking": False}, {}]
    assert c("qwq-32b") == [{}]
    assert c("gpt-6-luna") == [{"reasoning_effort": "none"}, {}]
    assert c("claude-x") == [{}]
    # qai-service: route alias -> qwen field, glm -> its own field, no 400 probing
    assert c("route-1", q) == [{"enable_thinking": False}, {}]
    assert c("glm-5.4", q) == [{"reasoning_effort": "low"}, {}]
    assert c("deepseek-v4.1-flash", q) == [{"enable_thinking": False}, {}]
    assert c("deepseek-v4.1-flash", "https://example.com/v1") == [{}]
    assert c("some-new-model", q) == [{}]
    # the alias / glm rules are scoped to qai-service
    assert c("route-1", "https://example.com/v1") == [{}]
    assert c("glm-5.4", "https://example.com/v1") == [{}]


@pytest.mark.asyncio
async def test_payload_has_reasoning_off_and_bigger_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_requests(
        monkeypatch, lambda n: httpx.Response(200, json={"choices": [{"message": {"content": "A title"}}]})
    )
    monkeypatch.setattr(mod, "_log", _Capture())
    gen = HttpLLMTitleGenerator(base_url="http://example.invalid/v1", model_name="qwen3.7-max")
    assert await gen.generate(_req()) == "A title"
    assert seen[0]["enable_thinking"] is False
    assert seen[0]["max_tokens"] == 100


@pytest.mark.asyncio
async def test_glm_on_qai_service_sends_working_field_first(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_requests(
        monkeypatch, lambda n: httpx.Response(200, json={"choices": [{"message": {"content": "A title"}}]})
    )
    monkeypatch.setattr(mod, "_log", _Capture())
    gen = HttpLLMTitleGenerator(base_url="http://qai-service.qualcomm.com:8012/v1", model_name="glm-5.4")
    assert await gen.generate(_req()) == "A title"
    assert len(seen) == 1  # no wasted 400 probe
    assert seen[0]["reasoning_effort"] == "low" and "enable_thinking" not in seen[0]


@pytest.mark.asyncio
async def test_400_everywhere_ends_with_bare_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(n: int) -> httpx.Response:
        if n < 2:
            return httpx.Response(400, text="unsupported")
        return httpx.Response(200, json={"choices": [{"message": {"content": "A title"}}]})

    seen = _capture_requests(monkeypatch, handler)
    monkeypatch.setattr(mod, "_log", _Capture())
    gen = HttpLLMTitleGenerator(base_url="http://qai-service.qualcomm.com:8012/v1", model_name="gpt-6-luna")
    assert await gen.generate(_req()) == "A title"
    assert len(seen) == 2
    assert "reasoning_effort" not in seen[1] and "enable_thinking" not in seen[1]


@pytest.mark.asyncio
async def test_unknown_model_400_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_requests(monkeypatch, lambda n: httpx.Response(400, text="bad"))
    monkeypatch.setattr(mod, "_log", _Capture())
    gen = HttpLLMTitleGenerator(base_url="http://example.invalid/v1", model_name="claude-x")
    assert await gen.generate(_req()) is None
    assert len(seen) == 1
