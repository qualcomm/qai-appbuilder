# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Per-round bookkeeping is DEBUG, so the default log says what happened, not how it was counted.

A 58-round turn used to write ~255 lines of token / cache / prompt bookkeeping, 43 % of the whole
log, all of it also stored with the message or available on ``chat.turn.end``. Nothing reads
those lines, but they are useful when someone is chasing a cache or token bug, so they stay
available at DEBUG (``QAI_LOGGING__LEVEL=DEBUG``). These tests pin both halves: absent at INFO,
present at DEBUG, so neither a re-promotion nor a deletion goes unnoticed.
"""

from __future__ import annotations

import io
import json
import logging
import re
from pathlib import Path

import pytest

from qai.platform.logging import configure_logging

from tests.unit.qai.chat.test_round_logging import run_turn

pytestmark = [pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[4]

#: Logged at DEBUG now, and reached by a scripted turn (the model here is a fake, so the events
#: of the real HTTP adapter and of the cache registry are not; the source check covers those).
BOOKKEEPING = (
    "chat.diag.turn_usage_fold",
    "chat.diag.tail_append_usage",
    "chat.diag.full_history_update_in",
    "chat.diag.full_history_update_out",
    "chat.diag.turn_usage_finalized",
    "chat.persona_memory.resolved",
)

#: Every call site that was demoted, so a refactor cannot quietly make one noisy again.
DEMOTED_EVENTS = (
    *BOOKKEEPING,
    "chat.diag.extract_usage",  # llm_stream.py: the real HTTP adapter
    "chat.diag.cache_read_signal",  # needs a provider cache registry
    "chat.diag.cache_capability_gate",
    "chat.diag.cache_capability_mark",
    "chat.diag.cache_capability_transition",
    "chat.diag.system_prompt_sections",
    "chat.diag.system_prompt_fingerprint",
    "chat.diag.context_badge",
    "chat.llm_stream.max_tokens_outgoing",
    "chat.compaction.overhead_estimate",
    "persistence.write_batch_coalesced",
    "chat.diag.subagent_usage",  # agent_tool.py: replaced by subagent.round / .end
)

#: What a person reads the default log for. These must keep their level.
KEPT = ("chat.turn.start", "chat.turn.end", "chat.round")


def _capture(level: str):
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level=level)  # type: ignore[arg-type]
    return stream


def _names(stream: io.StringIO) -> set[str]:
    out = set()
    for line in stream.getvalue().splitlines():
        try:
            out.add(json.loads(line).get("event"))
        except ValueError:
            continue
    return out


@pytest.fixture(autouse=True)
def _restore():
    yield
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


@pytest.mark.asyncio
async def test_the_default_log_has_no_per_round_bookkeeping() -> None:
    stream = _capture("INFO")
    await run_turn([["exec"], ["read"]])
    names = _names(stream)
    assert not [e for e in BOOKKEEPING if e in names], sorted(names)
    for kept in KEPT:
        assert kept in names, f"{kept} must stay at INFO"


@pytest.mark.asyncio
async def test_debug_brings_the_bookkeeping_back() -> None:
    stream = _capture("DEBUG")
    await run_turn([["exec"], ["read"]])
    names = _names(stream)
    missing = [e for e in BOOKKEEPING if e not in names]
    assert not missing, f"no longer logged at all (deleted, not demoted): {missing}"


@pytest.mark.asyncio
async def test_the_default_log_of_a_long_turn_is_short() -> None:
    stream = _capture("INFO")
    await run_turn([["exec"]] * 12)  # 13 rounds
    lines = [x for x in stream.getvalue().splitlines() if x.strip()]
    # before: ~8 bookkeeping lines per round on top of the useful ones
    assert len(lines) < 13 * 4, f"{len(lines)} lines for 13 rounds"


def _source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


@pytest.mark.parametrize("event", DEMOTED_EVENTS)
def test_each_demoted_event_is_still_emitted_and_only_at_debug(event: str) -> None:
    """Static check over the source: the call exists, and none of its calls is info/warning."""
    hits = []
    for path in (
        "src/qai/chat/application/use_cases/streaming.py",
        "src/qai/chat/application/use_cases/force_compact.py",
        "src/qai/chat/application/provider_cache_capability.py",
        "src/qai/chat/adapters/system_prompt_builder.py",
        "src/qai/chat/adapters/conversation_write_queue.py",
        "src/qai/chat/infrastructure/llm_stream.py",
        "src/qai/chat/adapters/agent_tool.py",
        "interfaces/http/routes/chat/_rest.py",
    ):
        for m in re.finditer(
            r"_log\.(\w+)\(\s*\"" + re.escape(event) + r"\"", _source(path)
        ):
            hits.append((path, m.group(1)))
    assert hits, f"{event} is not logged anywhere any more"
    assert {level for _, level in hits} == {"debug"}, hits


def test_file_guard_allow_is_debug_but_a_refusal_stays_visible() -> None:
    src = _source("apps/api/_file_guard_bridge.py")
    assert "_log.debug if result.decision is PolicyAction.ALLOW else _log.info" in src
    # and it is the only emitter of the event, so there is no second, noisy path
    assert len(re.findall(r"\"filesec\.decision\"", src)) == 1
