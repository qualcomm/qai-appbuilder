# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Large MCP results are saved to disk and only previewed in context.

Field case: an MCP ``log_grep`` returned up to 270K chars per call; with a
Claude model 50K of each stayed in context, so the window filled every 3-4
rounds. Over 16K chars an MCP body is now saved in full and only a 6K head +
6K tail preview stays, with the ``[full_output_saved] path=`` footer.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from qai.chat.adapters import (
    AdaptiveToolResultTruncator,
    McpServerRegistry,
    RegistryBackedToolInvocation,
)
from qai.chat.adapters.tool_result_truncator import (
    MCP_INLINE_HEAD,
    MCP_INLINE_TAIL,
    MCP_SPILL_THRESHOLD,
)
from qai.chat.application.ports import ToolResultTruncationRequest
from qai.chat.domain.mcp_server import McpServerConfig

pytestmark = pytest.mark.unit

CLAUDE = "anthropic::claude-5-5-opus"


@dataclass
class _Outcome:
    stored_path: str | None


class _Store:
    def __init__(self, path: str | None = "C:/data/tool_results/caseflow__log_grep_1.txt") -> None:
        self.path = path
        self.saved: list[str] = []

    def store(self, text: str, *, tool_name: str, force: bool = False) -> _Outcome:
        self.saved.append(text)
        return _Outcome(self.path)


def _truncator(store: Any = None, *, budget: int | None = None) -> AdaptiveToolResultTruncator:
    t = AdaptiveToolResultTruncator()
    t.overflow_store = store
    t.mcp_tool_predicate = lambda name: name.startswith("caseflow__")
    if budget is not None:
        t.tool_budget_provider = lambda name: budget
    return t


def _run(t: AdaptiveToolResultTruncator, text: str, tool: str = "caseflow__log_grep") -> Any:
    return t.truncate(
        ToolResultTruncationRequest(tool_name=tool, result_text=text, model_id=CLAUDE)
    )


BIG = "".join(f"line {i:06d} xlna vote 3\n" for i in range(12_000))  # ~270K chars


def test_big_mcp_result_is_saved_and_previewed() -> None:
    store = _Store()
    out = _run(_truncator(store), BIG)
    assert store.saved == [BIG]  # the whole body is on disk
    assert out.truncated
    assert out.text.startswith(BIG[:MCP_INLINE_HEAD])
    assert BIG[-MCP_INLINE_TAIL:] in out.text
    assert "[full_output_saved] path=C:/data/tool_results/caseflow__log_grep_1.txt" in out.text
    assert out.final_length < MCP_INLINE_HEAD + MCP_INLINE_TAIL + 1_000


def test_small_mcp_result_is_untouched() -> None:
    text = "x" * (MCP_SPILL_THRESHOLD - 1)
    store = _Store()
    out = _run(_truncator(store), text)
    assert out.text == text and not out.truncated and store.saved == []


@pytest.mark.parametrize("store", [None, _Store(path=None)])
def test_without_a_saved_copy_the_family_budget_applies(store: Any) -> None:
    # Nothing on disk -> a 12K preview would lose the middle for good; keep
    # the larger family budget (50K for Claude) instead.
    out = _run(_truncator(store), BIG)
    assert out.final_length > 40_000
    assert "[full_output_saved]" not in out.text


def test_a_server_cap_takes_precedence() -> None:
    out = _run(_truncator(_Store(), budget=100_000), BIG)
    assert out.final_length > 90_000


def test_non_mcp_tools_keep_the_family_budget() -> None:
    out = _run(_truncator(_Store()), BIG, tool="web_fetch")
    assert out.final_length > 40_000


def test_registry_knows_its_mcp_tools(tmp_path: Path) -> None:
    reg = McpServerRegistry(
        tools=RegistryBackedToolInvocation(),
        config_path=tmp_path / "mcp_servers.json",
        enabled=False,
        secret_store=None,
        ssl_verify=True,
        ssl_verify_provider=None,
        edition="internal",
    )
    asyncio.run(reg.add_server(McpServerConfig(name="caseflow", command="x")))
    assert reg.is_mcp_tool("caseflow__log_grep")
    assert reg.is_mcp_tool("mcp__caseflow__resources")
    assert not reg.is_mcp_tool("read")
    assert not reg.is_mcp_tool("other__tool")
