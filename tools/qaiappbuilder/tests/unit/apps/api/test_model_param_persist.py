# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Bridge: a learned per-model param is written onto that model's saved config."""

from __future__ import annotations

import asyncio
from typing import Any

from apps.api._model_resolver_bridge import ModelCatalogProviderLookupBridge


class _Registry:
    def __init__(self) -> None:
        self.rows = [
            {
                "provider_id": "qgenie",
                "config": {
                    "base_url": "https://q/v1",
                    "models": [
                        {"model_id": "azure::gpt-5.6-luna", "params": {"max_tokens": {"supported": False}}},
                        {"model_id": "other"},
                    ],
                },
            }
        ]
        self.saved: list[tuple[str, dict[str, Any]]] = []

    async def list_provider_configs(self) -> list[dict[str, Any]]:
        return self.rows

    async def save_provider_config(self, provider_id: str, config: dict[str, Any]) -> None:
        self.saved.append((provider_id, config))


def _bridge(reg: Any) -> ModelCatalogProviderLookupBridge:
    return ModelCatalogProviderLookupBridge(provider_registry=reg)


def test_persist_merges_into_params_and_leaves_other_models_alone() -> None:
    reg = _Registry()
    asyncio.run(_bridge(reg).persist_model_param("azure::gpt-5.6-luna", "tools_reasoning_effort_none", True))
    assert len(reg.saved) == 1
    pid, cfg = reg.saved[0]
    assert pid == "qgenie" and cfg["base_url"] == "https://q/v1"
    luna, other = cfg["models"]
    assert luna["params"] == {"max_tokens": {"supported": False}, "tools_reasoning_effort_none": True}
    assert "params" not in other
    assert "api_key" not in cfg


def test_persist_is_idempotent_and_unknown_model_is_a_noop() -> None:
    reg = _Registry()
    b = _bridge(reg)
    asyncio.run(b.persist_model_param("azure::gpt-5.6-luna", "tools_reasoning_effort_none", True))
    asyncio.run(b.persist_model_param("azure::gpt-5.6-luna", "tools_reasoning_effort_none", True))
    assert len(reg.saved) == 1
    asyncio.run(b.persist_model_param("nope", "tools_reasoning_effort_none", True))
    assert len(reg.saved) == 1


def test_persist_failure_is_swallowed() -> None:
    class Broken(_Registry):
        async def save_provider_config(self, provider_id: str, config: dict[str, Any]) -> None:
            raise RuntimeError("disk full")

    asyncio.run(_bridge(Broken()).persist_model_param("azure::gpt-5.6-luna", "x", 1))
