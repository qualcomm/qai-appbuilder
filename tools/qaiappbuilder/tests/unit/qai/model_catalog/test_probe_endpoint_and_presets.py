# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Provider presets + the unsaved-endpoint probe use case."""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

from qai.model_catalog.application.ports import ProviderProbeResult
from qai.model_catalog.application.use_cases.probe_endpoint import (
    ProbeProviderEndpointCommand,
    ProbeProviderEndpointUseCase,
)
from qai.model_catalog.domain.provider_presets import PROVIDER_PRESETS


class _FakeProbe:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def probe(self, *, base_url: str, api_key: str | None):
        self.calls.append((base_url, api_key))
        return ProviderProbeResult(ok=True, status=200, model_ids=("m1", "m2"))


def _run(coro):
    return asyncio.run(coro)


def test_presets_are_well_formed_and_have_no_models() -> None:
    ids = [p.id for p in PROVIDER_PRESETS]
    assert len(ids) == len(set(ids)), "preset ids must be unique"
    assert len(ids) >= 20
    for p in PROVIDER_PRESETS:
        u = urlparse(p.base_url)
        assert u.scheme in ("http", "https") and u.netloc, p.id
        assert p.region in ("cn", "intl"), p.id
        # a preset must not carry models (they come from /models)
        assert not hasattr(p, "models")
        if p.requires_api_key and p.api_key_url:
            assert p.api_key_url.startswith("https://"), p.id
        # no tracking params leaked from the source
        assert "aff=" not in p.api_key_url and "utm_" not in p.api_key_url


def test_qgenie_is_not_a_built_in_preset() -> None:
    # QGenie is an internal provider: it is saved by the first-launch flow / the
    # user, so it is deliberately NOT offered in the public preset list. The quota
    # reader still reads the saved provider under this id.
    from qai.model_catalog.application.use_cases.get_qgenie_quota import (
        QGENIE_PROVIDER_ID,
    )

    assert QGENIE_PROVIDER_ID == "qgenie"
    assert QGENIE_PROVIDER_ID not in {x.id for x in PROVIDER_PRESETS}


def test_probe_passes_trimmed_url_and_key_through() -> None:
    probe = _FakeProbe()
    uc = ProbeProviderEndpointUseCase(probe=probe)
    res = _run(
        uc.execute(
            ProbeProviderEndpointCommand(
                base_url=" https://api.example.com/v1 ", api_key=" sk-x "
            )
        )
    )
    assert res.ok and res.model_ids == ("m1", "m2")
    assert probe.calls == [("https://api.example.com/v1", "sk-x")]


def test_probe_blank_key_becomes_none_for_keyless_local() -> None:
    probe = _FakeProbe()
    uc = ProbeProviderEndpointUseCase(probe=probe)
    _run(
        uc.execute(
            ProbeProviderEndpointCommand(
                base_url="http://localhost:11434/v1", api_key="  "
            )
        )
    )
    assert probe.calls == [("http://localhost:11434/v1", None)]


def test_probe_rejects_non_http_url_without_calling_upstream() -> None:
    probe = _FakeProbe()
    uc = ProbeProviderEndpointUseCase(probe=probe)
    for bad in ("", "ftp://x", "api.example.com", "file:///etc/passwd"):
        res = _run(uc.execute(ProbeProviderEndpointCommand(base_url=bad)))
        assert not res.ok and res.error
    assert probe.calls == []


def test_command_repr_hides_api_key() -> None:
    cmd = ProbeProviderEndpointCommand(base_url="https://a.b", api_key="sk-secret")
    assert "sk-secret" not in repr(cmd)
