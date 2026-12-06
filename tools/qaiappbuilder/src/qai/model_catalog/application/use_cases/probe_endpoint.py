# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``ProbeProviderEndpointUseCase`` -- probe an UNSAVED ``base_url`` + key.

The "add cloud model" form fetches the provider's model list *before* the
provider is saved, using the values currently typed into the form (preset
or custom -- the backend does not distinguish). Nothing is persisted: the
key lives only for this call and is never logged or returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from qai.model_catalog.application.ports import (
    ProviderProbePort,
    ProviderProbeResult,
)

__all__ = ["ProbeProviderEndpointUseCase", "ProbeProviderEndpointCommand"]


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class ProbeProviderEndpointCommand:
    base_url: str
    api_key: str | None = None

    def __repr__(self) -> str:  # never leak the key into logs/tracebacks
        return f"ProbeProviderEndpointCommand(base_url={self.base_url!r}, api_key=***)"


class ProbeProviderEndpointUseCase:
    def __init__(self, *, probe: ProviderProbePort) -> None:
        self._probe = probe

    async def execute(
        self, command: ProbeProviderEndpointCommand
    ) -> ProviderProbeResult:
        base_url = (command.base_url or "").strip()
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return ProviderProbeResult(
                ok=False, error="base_url must be an http(s) URL"
            )
        api_key = (command.api_key or "").strip() or None
        return await self._probe.probe(base_url=base_url, api_key=api_key)
