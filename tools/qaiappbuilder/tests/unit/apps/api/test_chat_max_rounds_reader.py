# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``agent.max_rounds`` coercion in ``apps.api._chat_di``.

The Settings panel / a hand-edited ``forge.config`` may store the cap as an
int, a float or a string.  Valid positive values become the cap; empty / zero
means unlimited; ``bool`` and garbage are logged and treated as unlimited
(``True`` must not silently become a 1-round cap).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from apps.api import _chat_di
from apps.api._chat_di import _build_max_rounds_reader, _coerce_max_rounds


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (0, None),
        ("0", None),
        ("", None),
        ("   ", None),
        (5, 5),
        (1, 1),
        (5.0, 5),
        ("7", 7),
        (" 12 ", 12),
    ],
)
def test_coerce_valid_and_unlimited_values(
    value: Any, expected: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        _chat_di._log,
        "warning",
        lambda event, **kw: warnings.append((event, kw)),
    )
    assert _coerce_max_rounds(value) == expected
    assert warnings == []


@pytest.mark.parametrize(
    "value",
    [True, False, -3, 2.5, -1.0, 0.5, "abc", "-4", "3.5", "1e3", [5], {"n": 5}],
)
def test_coerce_invalid_values_warn_and_mean_unlimited(
    value: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        _chat_di._log,
        "warning",
        lambda event, **kw: warnings.append((event, kw)),
    )
    assert _coerce_max_rounds(value) is None
    assert warnings == [("chat.max_rounds_invalid", {"value": repr(value)})]


class _LoadDoc:
    def __init__(self, doc: Any) -> None:
        self._doc = doc

    async def execute(self, key: str) -> Any:
        assert key == "forge.config"
        return self._doc


def _read(doc: Any) -> int | None:
    container = SimpleNamespace(user_prefs=SimpleNamespace(load_document_use_case=_LoadDoc(doc)))
    return asyncio.run(_build_max_rounds_reader(container)())  # type: ignore[arg-type]


def test_reader_coerces_agent_section_value() -> None:
    assert _read({"agent": {"max_rounds": "8"}}) == 8
    assert _read({"agent": {"max_rounds": 3.0}}) == 3
    assert _read({"agent": {"max_rounds": True}}) is None
    assert _read({"agent": {"max_rounds": 0}}) is None
    assert _read({"agent": {}}) is None


def test_reader_falls_back_to_top_level_key() -> None:
    assert _read({"max_rounds": 4}) == 4
    assert _read(None) is None
