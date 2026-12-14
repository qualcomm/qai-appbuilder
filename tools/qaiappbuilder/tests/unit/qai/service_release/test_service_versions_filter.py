# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from qai.service_release.infrastructure.http_catalog_source import (
    HttpCatalogSource,
)


class _Settings:
    async def read(self):
        return SimpleNamespace(
            version_list_url="https://x/release_manifest.json",
            fetch_timeout_seconds=5,
            ssl_verify=False,
        )


def _manifest(*versions: str) -> str:
    return json.dumps(
        {
            "releases": [
                {"version": v, "download_url": f"https://x/{v}.zip"} for v in versions
            ]
        }
    )


def _source(text: str) -> HttpCatalogSource:
    src = HttpCatalogSource.__new__(HttpCatalogSource)
    src._settings = _Settings()

    async def fake_fetch(url, *, timeout, ssl_verify):
        return text

    src._fetch_text = fake_fetch
    return src


@pytest.mark.asyncio
async def test_only_supported_service_version_is_listed() -> None:
    got = await _source(_manifest("2.48.40", "2.3.7")).fetch_service_versions()
    assert [v.version for v in got] == ["2.48.40"]


@pytest.mark.asyncio
async def test_no_supported_version_raises() -> None:
    from qai.service_release.domain.errors import CatalogUnavailableError

    with pytest.raises(CatalogUnavailableError):
        await _source(_manifest("2.3.7")).fetch_service_versions()
