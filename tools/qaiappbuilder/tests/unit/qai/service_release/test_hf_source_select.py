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
MIRROR_URL = "https://hf-mirror.com" + PATH
BODY = b"x" * de._HF_PROBE_BYTES


def _factory(handler, seen=None):
    def make(**kwargs):
        kwargs.pop("proxy", None)
        if seen is not None:
            seen.append(kwargs.get("verify"))
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    return make


def _speeds(monkeypatch, official, mirror):
    """Patch _probe_host to return fixed speeds (None = unreachable)."""

    async def fake(client_factory, host, url, proxy, verify):
        return official if host == de._HF_OFFICIAL else mirror

    monkeypatch.setattr(de, "_probe_host", fake)


@pytest.fixture(autouse=True)
def _reset_cache():
    de._hf_host_cache = None
    yield
    de._hf_host_cache = None


async def _select():
    return await de._select_hf_url(_factory(lambda r: None), HF_URL)


@pytest.mark.asyncio
async def test_mirror_more_than_2x_faster_is_chosen(monkeypatch) -> None:
    _speeds(monkeypatch, 100.0, 201.0)
    assert await _select() == MIRROR_URL


@pytest.mark.asyncio
async def test_mirror_exactly_2x_keeps_official(monkeypatch) -> None:
    _speeds(monkeypatch, 100.0, 200.0)
    assert await _select() == HF_URL


@pytest.mark.asyncio
async def test_mirror_slightly_faster_keeps_official(monkeypatch) -> None:
    _speeds(monkeypatch, 100.0, 150.0)
    assert await _select() == HF_URL


@pytest.mark.asyncio
async def test_official_unreachable_uses_mirror(monkeypatch) -> None:
    _speeds(monkeypatch, None, 5.0)
    assert await _select() == MIRROR_URL


@pytest.mark.asyncio
async def test_mirror_unreachable_keeps_official(monkeypatch) -> None:
    _speeds(monkeypatch, 5.0, None)
    assert await _select() == HF_URL


@pytest.mark.asyncio
async def test_both_down_keeps_url_and_does_not_cache(monkeypatch) -> None:
    _speeds(monkeypatch, None, None)
    assert await _select() == HF_URL
    assert de._hf_host_cache is None


@pytest.mark.asyncio
async def test_result_is_cached(monkeypatch) -> None:
    calls = []

    async def fake(client_factory, host, url, proxy, verify):
        calls.append(host)
        return 100.0 if host == de._HF_OFFICIAL else 500.0

    monkeypatch.setattr(de, "_probe_host", fake)
    assert await _select() == MIRROR_URL
    n = len(calls)
    assert await _select() == MIRROR_URL
    assert len(calls) == n


@pytest.mark.asyncio
async def test_non_hf_url_makes_no_request() -> None:
    def handler(request):
        raise AssertionError("must not be called")

    url = "https://example.com/resolve/m.gguf"
    assert await de._select_hf_url(_factory(handler), url) == url


@pytest.mark.asyncio
async def test_probe_reads_256k_range_same_path_and_passes_verify() -> None:
    seen_req, seen_verify = [], []

    def handler(request):
        seen_req.append(request)
        return httpx.Response(206, content=BODY)

    speed = await de._probe_host(
        _factory(handler, seen_verify), "hf-mirror.com", HF_URL, "", False
    )
    assert speed and speed > 0
    req = seen_req[0]
    assert req.url.host == "hf-mirror.com" and req.url.path == PATH
    assert req.headers["range"] == f"bytes=0-{de._HF_PROBE_BYTES - 1}"
    assert seen_verify == [False]


@pytest.mark.asyncio
async def test_probe_error_status_or_exception_returns_none() -> None:
    assert await de._probe_host(
        _factory(lambda r: httpx.Response(503)), "hf-mirror.com", HF_URL, "", False
    ) is None

    def boom(request):
        raise httpx.ConnectError("x")

    assert await de._probe_host(
        _factory(boom), "hf-mirror.com", HF_URL, "", False
    ) is None
