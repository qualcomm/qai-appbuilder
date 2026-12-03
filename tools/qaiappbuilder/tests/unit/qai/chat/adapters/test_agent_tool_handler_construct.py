# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``AgentToolHandler`` must construct with the arguments the DI passes.

Regression (release/3.2.1): ``_task_ledger`` was assigned in ``__init__`` but missing from
``__slots__``, so the constructor raised ``AttributeError``. The DI caught it silently and every
sub-agent spawn then failed with "agent tool handler is not wired".
"""

from __future__ import annotations

import inspect
import re

import pytest

from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.application.task_usage_ledger import TaskUsageLedger

pytestmark = pytest.mark.unit


class _Llm:
    async def stream(self, *args, **kwargs):  # pragma: no cover - never called
        if False:
            yield None


def test_constructs_with_a_task_usage_ledger() -> None:
    ledger = TaskUsageLedger()
    handler = AgentToolHandler(llm=_Llm(), task_usage_ledger=ledger)  # type: ignore[arg-type]
    assert handler._task_ledger is ledger  # noqa: SLF001


def test_every_attribute_set_in_init_is_slotted() -> None:
    src = inspect.getsource(AgentToolHandler.__init__)
    assigned = set(re.findall(r"self\.(_[a-z_0-9]+)\s*(?::[^=\n]+)?=", src))
    assert assigned - set(AgentToolHandler.__slots__) == set()
