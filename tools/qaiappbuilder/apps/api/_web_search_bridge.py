# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Apps-layer bridge: build the web-search provider registry.

The ``web_search`` chat/coding tool is backed by a pluggable
:class:`SearchProviderRegistry`. Its only provider is the multi-engine ``web``
provider (:class:`IndependentSearchProvider`) from the shared-kernel package
``qai.platform.web_search``.

The registry is ``None`` only in the extreme case where ``web`` fails to
construct. The engine roster + tuning come from
``qai.platform.web_search.config``; per-engine api keys come from the
SecretStore.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qai.platform.logging import get_logger

if TYPE_CHECKING:  # pragma: no cover
    from qai.platform.persistence.secrets import SecretStore

__all__ = ["build_search_registry"]

_log = get_logger(__name__)


def build_search_registry(*, container: Any) -> Any | None:
    """Build the web-search provider registry, or ``None`` if empty.

    Registers the multi-engine ``web`` provider. Returns ``None`` only when it
    fails to construct (so there is no backend to offer).

    The registry is suitable to pass as ``search_registry=`` to
    ``build_default_tool_handlers`` (which then registers the ``web_search``
    tool) and to the chat-side web-search tool bridge.
    """
    try:
        from qai.platform.web_search import SearchProviderRegistry
    except Exception:  # pragma: no cover — shared kernel is always present
        return None

    secret_store = getattr(container, "secret_store", None)

    registry = SearchProviderRegistry()
    _register_independent_web(registry, container, secret_store)

    if len(registry) == 0:
        return None
    return registry


def _register_independent_web(
    registry: Any, container: Any, secret_store: SecretStore | None
) -> None:
    """Register the multi-engine ``web`` provider.

    Best-effort: a build/import failure is logged and skipped. The roster +
    tuning come from ``qai.platform.web_search.config``.
    """
    try:
        from qai.platform.web_search.config import (
            get_independent_search_config,
            get_search_engines,
        )
        from qai.platform.web_search.independent import IndependentSearchProvider
        from qai.platform.web_search.independent.quota import QuotaStore
        from qai.platform.web_search.independent.scoring import ScoreStore

        database = getattr(container, "database", None)
        if database is None:
            _log.warning("web_search.independent.no_database")
            return
        engine_specs = get_search_engines()
        # ``enabled_by_default = false`` in search_config.toml means "off until
        # the user turns it on". The scoring store owns that decision because
        # it is the seam that decides participation; pass the ids so a fresh
        # install seeds them ``forced_off`` instead of ``auto``.
        default_off = frozenset(
            str(spec.get("engine_id"))
            for spec in engine_specs
            if not spec.get("enabled_by_default", True)
        )
        score_store = ScoreStore(database, default_off_engines=default_off)
        quota_store = QuotaStore(database)
        provider = IndependentSearchProvider(
            engine_specs_raw=engine_specs,
            independent_cfg=get_independent_search_config(),
            score_store=score_store,
            quota_store=quota_store,
            secret_store=secret_store,
        )
        registry.register("web", provider, default=True)
        _log.info(
            "web_search.independent.registered",
            extra={"engine_ids": [s.get("engine_id") for s in engine_specs]},
        )
    except Exception:  # noqa: BLE001 — never break chat startup
        _log.warning("web_search.independent.register_failed", exc_info=True)
