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


def test_filesec_decision_has_a_single_emitter() -> None:
    src = _source("apps/api/_file_guard_bridge.py")
    # the only emitter of the event, so there is no second, noisy path
    assert len(re.findall(r"\"filesec\.decision\"", src)) == 1


def _decision_level(*, allow: bool, audit_only_override: bool = False) -> str | None:
    """Run the real FileGuard bridge's path check against a scripted PolicyCenter answer and
    return the level ``filesec.decision`` was written at (``None``: not at INFO or above)."""
    import asyncio
    from types import SimpleNamespace

    from apps.api._file_guard_bridge import FileGuardFacade
    from qai.ai_coding.infrastructure.tools.errors import ToolGuardDenied
    from qai.security.domain.value_objects import PolicyAction

    class _Check:
        async def execute(self, **_: object) -> object:
            return SimpleNamespace(
                decision=PolicyAction.ALLOW if allow else PolicyAction.DENY,
                would_ask=False,
                ask_block_reason=None,
                matched_rule_id="r1",
                matched_grant_id=None,
                audit_id="a1",
                audit_only_override=audit_only_override,
            )

    stream = _capture("INFO")
    guard = FileGuardFacade(
        file_guard_enabled=True, allow_exec_tool=True, check_permission_use_case=_Check()
    )
    try:
        asyncio.run(
            guard._enforce_path(  # noqa: SLF001
                path="C:/x/y.txt", read=True, write=False, error_code="denied"
            )
        )
    except ToolGuardDenied:
        pass
    for line in stream.getvalue().splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("event") == "filesec.decision":
            return rec.get("level")
    return None


def test_a_routine_file_guard_allow_is_debug() -> None:
    assert _decision_level(allow=True) is None


def test_a_file_guard_refusal_stays_at_info() -> None:
    assert _decision_level(allow=False) == "INFO"


def test_an_audit_only_violation_stays_at_info() -> None:
    # audit-only mode turns a DENY into an ALLOW and sets audit_only_override: that is a
    # violation the mode promises to record, not a routine allow
    assert _decision_level(allow=True, audit_only_override=True) == "INFO"
