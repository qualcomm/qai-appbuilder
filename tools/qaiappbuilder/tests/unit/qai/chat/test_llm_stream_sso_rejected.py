# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A 401 for a sign-in token asks for a new sign-in, not for an API key."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from tests.unit.qai.chat.fakes import FakeIdGenerator

from qai.chat.application.ports import LLMStreamRequest
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("is_sso", "code", "rejected"),
    [
        (True, "chat.llm.sso_token_missing", ["jwt"]),
        (False, "chat.llm.auth_failed", []),
    ],
)
def test_upstream_401(is_sso: bool, code: str, rejected: list[str]) -> None:
    seen: list[str] = []
    stream = HttpOpenAICompatibleLLMStream(
        base_url="http://llm.test/v1",
        api_key="jwt",
        model="route-1",
        ids=FakeIdGenerator(),
        credential_is_sso=is_sso,
        on_sso_rejected=seen.append,
        client_factory=lambda *, timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(401, text="no"))
        ),
    )
    request = LLMStreamRequest(
        conversation_id=ConversationId("c-1"),
        tab_id=TabId("t-1"),
        prompt=MessageContent(text="hi"),
        history=(),
        model_hint="route-1",
    )

    async def run() -> list[str]:
        return [str(f.payload) async for f in stream.stream(request)]

    frames = asyncio.run(run())

    assert any(code in payload for payload in frames)
    assert seen == rejected
