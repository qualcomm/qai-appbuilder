# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Compaction is bounded by a window ratio AND an absolute token cap."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.application._token_estimate_helpers import (
    compacted_during_last_measured_turn,
)
from qai.chat.application.use_cases._compaction_engine import (
    CompactionCheckpointEngine,
)
from qai.chat.application.use_cases.refresh_digest import _clip_digest_input
from qai.chat.domain.compaction_budget import capped_keep_ratio, trigger_threshold
from qai.chat.domain.content import MessageRole


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        (1_000_000, 200_000),
        (200_000, 160_000),
        (128_000, 102_400),
        (32_000, 25_600),
    ],
)
def test_trigger_is_the_smaller_of_ratio_and_cap(window: int, expected: int) -> None:
    assert trigger_threshold(window, 0.8) == expected


def test_trigger_cap_zero_keeps_the_ratio() -> None:
    assert trigger_threshold(1_000_000, 0.8, 0) == 800_000


@pytest.mark.parametrize(
    "extra", [{"overhead_tokens": 100_000}, {"last_compacted_tokens": 170_000}]
)
def test_trigger_relaxes_to_a_bounded_cap(extra: dict[str, int]) -> None:
    assert trigger_threshold(1_000_000, 0.8, **extra) == 300_000
    # Never past the ratio limit of the window itself.
    assert trigger_threshold(200_000, 0.8, **extra) == 160_000


def test_a_lowered_cap_relaxes_to_at_most_double() -> None:
    assert trigger_threshold(1_000_000, 0.8, 80_000, overhead_tokens=50_000) == 160_000


def test_a_normal_compacted_size_does_not_relax() -> None:
    # A large fixed prompt (59K) plus the full 60K of kept history.
    assert (
        trigger_threshold(
            1_000_000, 0.8, overhead_tokens=59_000, last_compacted_tokens=125_000
        )
        == 200_000
    )


def test_keep_ratio() -> None:
    assert capped_keep_ratio(1_000_000, 0.35) == pytest.approx(0.06)
    assert capped_keep_ratio(128_000, 0.35) == 0.35
    assert capped_keep_ratio(1_000_000, 0.35, keep_cap=0, trigger_cap=0) == 0.35
    # Keeping as much as the trigger would compact again at once.
    assert capped_keep_ratio(1_000_000, 0.35, trigger_cap=80_000) == pytest.approx(0.04)


class _Compressor:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def compress(self, messages: list[dict[str, Any]], **kwargs: Any):
        self.kwargs = kwargs
        return messages[-2:]


def _engine(compressor: _Compressor, prefs: dict[str, Any] | None = None):
    return CompactionCheckpointEngine(
        compressor=compressor,
        ratio_provider=(lambda: prefs) if prefs is not None else None,
        threshold_ratio=0.8,
        target_ratio=0.5,
        preserve_tail=2,
    )


def _compress(engine: CompactionCheckpointEngine, eff_prompt: int, overhead: int = 0):
    return asyncio.run(
        engine.maybe_compress(
            checkpoint_key="c",
            assembled_wire=[{"role": "user", "content": f"m{i}"} for i in range(6)],
            history_messages_since_anchor=[],
            anchor_index=0,
            anchor_message_id=None,
            completed_rounds=None,
            model_hint="cloud-model",
            context_limit=1_000_000,
            measured_eff_prompt=eff_prompt,
            overhead_tokens=overhead,
        )
    )


def test_engine_compacts_a_large_window_at_the_cap() -> None:
    compressor = _Compressor()
    engine = _engine(compressor)
    assert _compress(engine, 199_000) is None
    assert _compress(engine, 210_000) is not None
    assert compressor.kwargs["target_window_ratio"] == pytest.approx(0.06)
    assert compressor.kwargs["protect_ratio"] == pytest.approx(0.06)


def test_engine_reports_history_size_without_the_fixed_prompt() -> None:
    compressor = _Compressor()
    assert _compress(_engine(compressor), 210_000, overhead=40_000) is not None
    assert compressor.kwargs["wire_actual_tokens"] == 170_000


def test_engine_infers_the_fixed_prompt_mid_turn() -> None:
    # No overhead figure mid-turn: the tiny history must not be sized as 200K.
    compressor = _Compressor()
    assert _compress(_engine(compressor), 210_000) is not None
    assert compressor.kwargs["wire_actual_tokens"] < 1_000


def test_engine_honours_user_caps() -> None:
    compressor = _Compressor()
    engine = _engine(compressor, {"trigger_cap": 0, "keep_cap": 0})
    assert _compress(engine, 700_000) is None
    assert _compress(engine, 810_000) is not None
    assert compressor.kwargs["target_window_ratio"] == 0.35


def test_digest_input_keeps_head_and_newest_tail() -> None:
    text = "TASK" + "x" * 500_000 + "NEWEST"
    clipped = _clip_digest_input(text, 30_000)
    assert len(clipped) < 30_200
    assert clipped.startswith("TASK") and clipped.endswith("NEWEST")
    assert _clip_digest_input("short", 30_000) == "short"


def test_a_mid_turn_compaction_makes_the_turn_measurement_stale() -> None:
    def message(role: MessageRole, usage: dict[str, int] | None = None):
        return SimpleNamespace(role=role, usage=usage)

    used = {"prompt_tokens": 1}
    conv = SimpleNamespace(
        messages=[
            message(MessageRole.USER),
            message(MessageRole.ASSISTANT, used),
            message(MessageRole.USER),
            message(MessageRole.ASSISTANT, used),
        ]
    )
    # Taken before the last turn started (presend / post-turn): still valid.
    assert not compacted_during_last_measured_turn(conv, 2)
    # Taken while the last turn was running: stale.
    assert compacted_during_last_measured_turn(conv, 3)
