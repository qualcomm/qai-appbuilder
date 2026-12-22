# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Pluggable web-search provider framework (shared kernel).

This shared-kernel package backs the ``web_search`` chat/coding tool:

* :class:`SearchResult` / :class:`SearchProviderPort` — the stable abstraction
  every backend speaks (``ports``).
* :class:`SearchProviderRegistry` — selects a backend by id, with a default
  (``registry``).
* :class:`IndependentSearchProvider` — the multi-engine ``web`` provider
  (baidu / bing / mojeek / google_browser / brave / tavily / gemini)
  (``independent``). The DI seam registers it as the ``web`` provider.

Layering: this package depends only on the stdlib (via ``config`` / ``ports`` /
``registry``) and its own ``independent`` sub-tree. It imports nothing from any
bounded context, so the shared kernel never inverts.
"""

from __future__ import annotations

from qai.platform.web_search.independent import IndependentSearchProvider
from qai.platform.web_search.ports import (
    SearchProviderPort,
    SearchResult,
)
from qai.platform.web_search.registry import (
    SearchProviderRegistry,
    UnknownSearchProviderError,
)

__all__ = [
    "IndependentSearchProvider",
    "SearchProviderPort",
    "SearchProviderRegistry",
    "SearchResult",
    "UnknownSearchProviderError",
]
