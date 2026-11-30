# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
from __future__ import annotations

import asyncio

import httpx
import pytest

from qai.service_release.infrastructure import download_engine as de

PATH = "/o/r/resolve/main/m.gguf"
HF_URL = "https://huggingface.co" + PATH


def _factory(handler):
    def make(**kwargs):
        kwargs.pop("proxy", None)
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    return make


@pytest.fixture(autouse=True)
def _reset_cache():
    de._hf_host_cache = None
    yield
    de._hf_host_cache = None


@pytest.mark.asyncio
async def test_official_reachable_keeps_url() -> None:
    def handler(request):
        if request.url.host == "hf-mirror.com":
            raise httpx.ConnectError("x")
        return httpx.Response(302, headers={"location": "https://cdn/x"})

    assert await de._select_hf_url(_factory(handler), HF_URL) == HF_URL


@pytest.mark.asyncio
async def test_official_down_switches_host_only() -> None:
    def handler(request):
        if request.url.host == "huggingface.co":
            raise httpx.ConnectTimeout("x")
        assert request.url.path == PATH
        return httpx.Response(302)

    got = await de._select_hf_url(_factory(handler), HF_URL)
    assert got == "https://hf-mirror.com" + PATH


@pytest.mark.asyncio
async def test_both_down_keeps_url_and_does_not_cache() -> None:
    def handler(request):
        raise httpx.ConnectError("x")

    assert await de._select_hf_url(_factory(handler), HF_URL) == HF_URL
    assert de._hf_host_cache is None


@pytest.mark.asyncio
async def test_result_is_cached() -> None:
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(302)

    await de._select_hf_url(_factory(handler), HF_URL)
    n = len(calls)
    await de._select_hf_url(_factory(handler), HF_URL)
    assert len(calls) == n


@pytest.mark.asyncio
async def test_non_hf_url_makes_no_request() -> None:
    def handler(request):
        raise AssertionError("must not be called")

    url = "https://example.com/resolve/m.gguf"
    assert await de._select_hf_url(_factory(handler), url) == url
