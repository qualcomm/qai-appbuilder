# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``/v1/models`` body parsing: standard OpenAI and QGenie shapes."""

from __future__ import annotations

import json

from qai.model_catalog.infrastructure.http_provider_probe import (
    _extract_model_ids,
)


def test_openai_shape_keeps_order() -> None:
    body = json.dumps({"data": [{"id": "b"}, {"id": "a"}, {"model": "c"}, {"x": 1}]})
    assert _extract_model_ids(body) == ("b", "a", "c")


def test_qgenie_shape_expands_aliases_of_chat_models_sorted() -> None:
    body = json.dumps(
        {
            "models": [
                {
                    "name": ["Pro", "anthropic::claude-4-6-opus"],
                    "model_name": "x",
                    "capabilities": ["chat"],
                    "model_type": {"is_tool_supported": True},
                },
                {
                    "name": "Turbo",  # a bare string is accepted too
                    "capabilities": [],
                    "model_type": {"is_chat": True},
                },
                {"name": ["embed-1"], "capabilities": ["embedding"]},  # not chat
                {
                    "name": ["no-tools"],
                    "capabilities": ["chat"],
                    "model_type": {"is_tool_supported": False},
                },
                {"name": ["Pro"], "capabilities": ["chat"]},  # duplicate alias
            ]
        }
    )
    assert _extract_model_ids(body) == (
        "Pro",
        "Turbo",
        "anthropic::claude-4-6-opus",
    )


def test_unknown_or_broken_bodies_yield_nothing() -> None:
    for body in ("", "not json", "[]", "{}", '{"data": "x"}', '{"models": 3}'):
        assert _extract_model_ids(body) == ()
