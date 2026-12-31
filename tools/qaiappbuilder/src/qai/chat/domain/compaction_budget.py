# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Compaction limits bounded by BOTH a window ratio and an absolute size.

A ratio alone scales with the model window: at 80% a 1M model compacted only
at 800K tokens, and every round until then re-sent the whole history. The
smaller of ratio and absolute cap wins, so small-window models keep their
ratio behaviour and large ones are bounded.

A cap of ``0`` (or less) switches that cap off. Pure arithmetic, no IO.
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "DEFAULT_KEEP_CAP_TOKENS",
    "DEFAULT_TRIGGER_CAP_TOKENS",
    "RELAXED_TRIGGER_CAP_TOKENS",
    "capped_keep_ratio",
    "trigger_threshold",
]

#: Compaction starts no later than this many tokens.
DEFAULT_TRIGGER_CAP_TOKENS: Final[int] = 200_000
#: History kept by a compaction pass, at most.
DEFAULT_KEEP_CAP_TOKENS: Final[int] = 60_000
#: Trigger cap used while the normal one would only thrash.
RELAXED_TRIGGER_CAP_TOKENS: Final[int] = 300_000

#: Relax when the fixed prompt alone takes this share of the threshold ...
_RELAX_OVERHEAD_SHARE: Final[float] = 0.5
#: ... or the previous pass could not get the context below this share of it.
_RELAX_RESIDUE_SHARE: Final[float] = 0.85


def trigger_threshold(
    window: int,
    ratio: float,
    cap: int = DEFAULT_TRIGGER_CAP_TOKENS,
    *,
    overhead_tokens: int = 0,
    last_compacted_tokens: int = 0,
) -> int:
    """Token count at which compaction starts.

    ``min(window * ratio, cap)``. The cap widens (to twice its value, at most
    :data:`RELAXED_TRIGGER_CAP_TOKENS`) when compaction cannot make room below
    it, so a small cap does not summarise on every check.
    """
    by_ratio = int(window * ratio)
    cap = int(cap)
    if cap <= 0 or by_ratio <= cap:
        return by_ratio
    if (
        overhead_tokens >= cap * _RELAX_OVERHEAD_SHARE
        or last_compacted_tokens >= cap * _RELAX_RESIDUE_SHARE
    ):
        # At most double the user's cap: a lowered cap must not jump to 300K.
        relaxed = max(cap, min(2 * cap, RELAXED_TRIGGER_CAP_TOKENS))
        return min(by_ratio, relaxed)
    return cap


def capped_keep_ratio(
    window: int,
    ratio: float,
    keep_cap: int = DEFAULT_KEEP_CAP_TOKENS,
    trigger_cap: int = DEFAULT_TRIGGER_CAP_TOKENS,
) -> float:
    """``ratio`` lowered so that ``window * ratio`` stays within ``keep_cap``.

    The kept size is also held to half the trigger cap: keeping as much as the
    trigger would compact again immediately.
    """
    keep_cap = int(keep_cap)
    if int(trigger_cap) > 0:
        half = int(trigger_cap) // 2
        keep_cap = min(keep_cap, half) if keep_cap > 0 else 0
    if window <= 0 or keep_cap <= 0:
        return ratio
    return min(ratio, keep_cap / window)
