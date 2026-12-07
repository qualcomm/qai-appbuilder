# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A completion notice records which agent it is addressed to.

A background process's notice is addressed to the agent that started it; a sub-agent's own
completion is always addressed to the main agent. Rows written before this key existed have no
value, and readers treat that as ``"main"``.
"""

from __future__ import annotations

import pytest

from qai.chat.adapters.background_job_dispatcher import _build_system_notice
from qai.chat.domain.message import (
    SYSTEM_NOTICE_KIND_BG,
    SYSTEM_NOTICE_META_OWNER_AGENT_ID,
)
from qai.platform.ids import UlidGenerator

pytestmark = pytest.mark.unit


def _notice(**kw):
    return _build_system_notice(
        ids=UlidGenerator(),
        content_text="finished",
        dedup_key="bgp:bgp_1:failed",
        kind=SYSTEM_NOTICE_KIND_BG,
        source_id="bgp_1",
        **kw,
    )


def test_notice_defaults_to_the_main_agent() -> None:
    assert _notice().meta[SYSTEM_NOTICE_META_OWNER_AGENT_ID] == "main"


def test_notice_carries_the_owning_subagent() -> None:
    msg = _notice(owner_agent_id="SUBAGENT1")
    assert msg.meta[SYSTEM_NOTICE_META_OWNER_AGENT_ID] == "SUBAGENT1"


def test_the_key_name_is_stable() -> None:
    # Persisted in message meta_json - renaming it would orphan stored rows.
    assert SYSTEM_NOTICE_META_OWNER_AGENT_ID == "owner_agent_id"
