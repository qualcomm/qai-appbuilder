# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``GET /api/chat/subagents/{id}`` says WHY a failed background run failed.

The session row stores only ``status=error``; the reason is the spawn bridge's
in-memory ``SubAgentError`` on the run's job. The parent card's reconcile poll
reads this endpoint, so without the reason the card turned red with nothing in
it. No schema change: the three fields are tail-appended and filled only while
the bridge still tracks the job.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from interfaces.http.routes.chat._rest import (
    SubAgentDetailResponse,
    _attach_subagent_failure,
)
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind

pytestmark = pytest.mark.unit

SID = "01SUBAGENTFAILED0000000000"
_SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"


def _detail(status: str = "error") -> SubAgentDetailResponse:
    return SubAgentDetailResponse(
        subagent_id=SID, status=status, owner="main_agent", subagent_type="explore",
        title="t", prompt_preview="p", rounds=1, created_at="c", updated_at="u", messages=[],
    )


class _Bridge:
    def __init__(self, job: Any) -> None:
        self.job = job
        self.asked: list[str] = []

    def status(self, subagent_id: str) -> Any:
        self.asked.append(subagent_id)
        return self.job


def test_a_tracked_failed_job_fills_the_reason() -> None:
    error = SubAgentError(
        kind=SubAgentErrorKind.EXECUTION,
        message="No LLM endpoint is configured for model 'no-such-model-xyz'.",
        subagent_id=SID,
        recovery_hint="Fix the sub-agent model setting.",
    )
    bridge = _Bridge(SimpleNamespace(error=error))
    detail = _detail()
    _attach_subagent_failure(detail, bridge)
    assert bridge.asked == [SID]
    assert detail.error_kind == "execution"
    assert detail.error_message == "No LLM endpoint is configured for model 'no-such-model-xyz'."
    assert detail.recovery_hint == "Fix the sub-agent model setting."


def test_the_message_is_masked() -> None:
    error = SubAgentError(
        kind=SubAgentErrorKind.EXECUTION, message=f"upstream 500 api_key={_SECRET}",
    )
    detail = _detail()
    _attach_subagent_failure(detail, _Bridge(SimpleNamespace(error=error)))
    assert detail.error_message is not None
    assert "upstream 500" in detail.error_message and _SECRET not in detail.error_message


@pytest.mark.parametrize(
    "bridge",
    [
        None,                                   # no bridge wired
        _Bridge(None),                          # job evicted / process restarted
        _Bridge(SimpleNamespace(error=None)),   # job without an error
    ],
)
def test_no_reason_leaves_the_fields_empty(bridge: Any) -> None:
    detail = _detail()
    _attach_subagent_failure(detail, bridge)
    assert (detail.error_kind, detail.error_message, detail.recovery_hint) == (None, None, None)


def test_a_broken_bridge_never_fails_the_request() -> None:
    class _Boom:
        def status(self, subagent_id: str) -> Any:
            raise RuntimeError("registry gone")

    detail = _detail()
    _attach_subagent_failure(detail, _Boom())
    assert detail.error_message is None


def test_the_fields_are_optional_tail_fields() -> None:
    dumped = _detail("done").model_dump()
    assert list(dumped)[-3:] == ["error_kind", "error_message", "recovery_hint"]
    assert dumped["error_kind"] is None
