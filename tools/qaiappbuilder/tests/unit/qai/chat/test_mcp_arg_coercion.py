# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""MCP tool arguments: a number / boolean the model sent as a STRING is repaired before the call.

Real incident: ``qualcomm-skills-mcp`` (a Rust server) declares ``top_k`` as
``{"type": ["integer", "null"], "format": "int64"}``. The model sent ``"top_k": "5"`` about half
of the time and the server answered ``invalid type: string "5", expected i64``; the model often
repeated the same mistake. Only an UNAMBIGUOUS repair is made; everything else passes through.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from qai.chat.adapters import RegistryBackedToolInvocation
from qai.chat.adapters.mcp_client import (
    McpToolInvocationAdapter,
    coerce_arguments_to_schema as coerce,
)
from qai.chat.application.ports import ToolInvocationRequest
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.mcp_server import McpServerConfig

# the schema the REV_3.0 exe really advertises for search_skills
SEARCH_SKILLS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "top_k": {"type": ["integer", "null"], "format": "int64"},
        "tech_area": {"type": ["string", "null"]},
        "source": {"type": ["string", "null"]},
    },
    "required": ["query"],
}


# ── the incident ────────────────────────────────────────────────────────────


def test_the_real_incident_top_k_string_becomes_an_int() -> None:
    out = coerce({"query": "hdf qdss log decode extract packet", "top_k": "5"}, SEARCH_SKILLS)
    assert out == {"query": "hdf qdss log decode extract packet", "top_k": 5}
    assert type(out["top_k"]) is int


@pytest.mark.parametrize(
    "schema_type",
    ["integer", ["integer", "null"], ["null", "integer"], ["integer"]],
)
def test_every_spelling_of_integer_is_recognised(schema_type: Any) -> None:
    assert coerce({"n": "10"}, {"properties": {"n": {"type": schema_type}}}) == {"n": 10}


def test_anyof_and_oneof_integer_are_recognised() -> None:
    for kw in ("anyOf", "oneOf"):
        sch = {"properties": {"n": {kw: [{"type": "integer"}, {"type": "null"}]}}}
        assert coerce({"n": "7"}, sch) == {"n": 7}


@pytest.mark.parametrize("text, expected", [("5", 5), ("-3", -3), ("+4", 4), ("  12  ", 12), ("007", 7)])
def test_integer_text_forms(text: str, expected: int) -> None:
    assert coerce({"n": text}, {"properties": {"n": {"type": "integer"}}}) == {"n": expected}


# ── number / boolean ────────────────────────────────────────────────────────


def test_number_property_gets_a_float_and_keeps_an_integral_value_a_float() -> None:
    sch = {"properties": {"x": {"type": "number"}}}
    assert coerce({"x": "0.5"}, sch) == {"x": 0.5}
    assert coerce({"x": "1e3"}, sch) == {"x": 1000.0}
    assert coerce({"x": ".25"}, sch) == {"x": 0.25}
    assert type(coerce({"x": "3"}, sch)["x"]) is float


def test_integer_or_number_prefers_int_when_the_value_is_integral() -> None:
    sch = {"properties": {"x": {"type": ["integer", "number"]}}}
    assert type(coerce({"x": "3"}, sch)["x"]) is int
    assert coerce({"x": "3.5"}, sch) == {"x": 3.5}


@pytest.mark.parametrize("text, expected", [("true", True), ("false", False), ("True", True), (" FALSE ", False)])
def test_boolean_words(text: str, expected: bool) -> None:
    assert coerce({"b": text}, {"properties": {"b": {"type": "boolean"}}}) == {"b": expected}


def test_boolean_property_does_not_accept_1_0_yes_no() -> None:
    sch = {"properties": {"b": {"type": "boolean"}}}
    for text in ("1", "0", "yes", "no", "on", ""):
        assert coerce({"b": text}, sch) == {"b": text}


# ── things that must NOT change ─────────────────────────────────────────────


def test_a_string_property_is_never_touched() -> None:
    sch = {"properties": {"query": {"type": "string"}, "id": {"type": ["string", "null"]}}}
    assert coerce({"query": "5", "id": "true"}, sch) == {"query": "5", "id": "true"}


def test_a_property_that_accepts_string_and_integer_keeps_the_string() -> None:
    sch = {"properties": {"v": {"type": ["string", "integer"]}}}
    assert coerce({"v": "5"}, sch) == {"v": "5"}
    sch2 = {"properties": {"v": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}}
    assert coerce({"v": "5"}, sch2) == {"v": "5"}


@pytest.mark.parametrize("text", ["five", "5 ", "5x", "", "1.5", "0x10", "1,000", "5.0", "NaN", "inf"])
def test_unparsable_or_fractional_text_is_left_for_the_server_to_reject(text: str) -> None:
    out = coerce({"n": text}, {"properties": {"n": {"type": "integer"}}})
    # "5 " is whitespace-padded and DOES parse; everything else must stay a string
    assert out == ({"n": 5} if text.strip() == "5" else {"n": text})


def test_already_correct_types_are_untouched() -> None:
    sch = {"properties": {"n": {"type": "integer"}, "b": {"type": "boolean"}}}
    assert coerce({"n": 5, "b": True}, sch) == {"n": 5, "b": True}
    # a bool is not turned into an int, and an int not into a bool
    assert coerce({"n": True}, sch) == {"n": True}
    assert coerce({"b": 1}, sch) == {"b": 1}


def test_null_and_missing_values_are_untouched() -> None:
    assert coerce({"top_k": None}, SEARCH_SKILLS) == {"top_k": None}
    assert coerce({"query": "q"}, SEARCH_SKILLS) == {"query": "q"}


def test_unknown_keys_and_nested_values_are_untouched() -> None:
    sch = {"properties": {"opts": {"type": "object"}, "items": {"type": "array"}}}
    args = {"opts": {"top_k": "5"}, "items": ["1", "2"], "extra": "9"}
    assert coerce(args, sch) == args


def test_no_schema_or_no_properties_means_no_change() -> None:
    assert coerce({"n": "5"}, None) == {"n": "5"}
    assert coerce({"n": "5"}, {}) == {"n": "5"}
    assert coerce({"n": "5"}, {"properties": "garbage"}) == {"n": "5"}
    assert coerce({"n": "5"}, {"properties": {"n": "garbage"}}) == {"n": "5"}
    assert coerce({"n": "5"}, {"properties": {"n": {}}}) == {"n": "5"}
    assert coerce(None, SEARCH_SKILLS) == {}


def test_the_input_dict_is_not_mutated() -> None:
    src = {"query": "q", "top_k": "5"}
    out = coerce(src, SEARCH_SKILLS)
    assert src == {"query": "q", "top_k": "5"} and out is not src


def test_huge_digit_strings_do_not_crash() -> None:
    out = coerce({"n": "9" * 40}, {"properties": {"n": {"type": "integer"}}})
    assert out["n"] == int("9" * 40)  # python ints are unbounded; the server decides if it fits


# ── end to end through the adapter + registry (what the model's call really goes through) ──


def _request(tool: str, arguments: dict[str, Any]) -> ToolInvocationRequest:
    return ToolInvocationRequest(
        tab_id=TabId("t"), conversation_id=ConversationId("c"), tool_name=tool, arguments=arguments
    )


def test_through_the_registry_the_server_receives_an_int() -> None:
    cfg = McpServerConfig(name="srv", command="x")
    seen: list[dict[str, Any]] = []

    async def invoker(config: McpServerConfig, name: str, args: dict[str, Any]) -> str:
        seen.append(args)
        return "ok"

    adapter = McpToolInvocationAdapter(
        tool_name="search_skills", config_provider=lambda: cfg, invoker=invoker, schema=SEARCH_SKILLS
    )
    tools = RegistryBackedToolInvocation()
    tools.register("srv__search_skills", adapter.invoke, schema=None)

    inv = asyncio.run(tools.invoke(_request("srv__search_skills", {"query": "q", "top_k": "5"})))
    assert inv.ok is True
    assert seen == [{"query": "q", "top_k": 5}] and type(seen[0]["top_k"]) is int


def test_adapter_without_a_schema_behaves_exactly_as_before() -> None:
    cfg = McpServerConfig(name="srv", command="x")
    seen: list[dict[str, Any]] = []

    async def invoker(config: McpServerConfig, name: str, args: dict[str, Any]) -> str:
        seen.append(args)
        return "ok"

    adapter = McpToolInvocationAdapter(tool_name="t", config_provider=lambda: cfg, invoker=invoker)
    asyncio.run(adapter.invoke(_request("srv__t", {"top_k": "5"})))
    assert seen == [{"top_k": "5"}]


def test_registry_hands_each_tools_own_schema_to_its_adapter() -> None:
    """Source tripwire: _register_tools must pass ``schema=tool.schema`` -- without it the repair is silently off."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[4] / "src/qai/chat/adapters/mcp_client.py").read_text(encoding="utf-8")
    block = src[src.index("adapter = McpToolInvocationAdapter(") :]
    assert "schema=tool.schema" in block[: block.index(")\n") + 1]
