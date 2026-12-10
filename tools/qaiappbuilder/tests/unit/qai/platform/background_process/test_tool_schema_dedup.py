# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``background_process`` must not repeat text the ``exec`` description carries.

Every request offers both tools, and ``exec`` already embeds the shared
fragments verbatim (~3.4 KB + the ~0.6 KB shell-alias text). Repeating them in
``background_process`` cost ~4 KB per request for zero extra information.
The schema's *structure* (names, types, enums, ranges, ``required``) is frozen
here so a future edit cannot silently change how the tool is called.
"""

from __future__ import annotations

import json

from qai.platform.background_process.tool_schemas import (
    BACKGROUND_PROCESS_TOOL_DESCRIPTION,
    BACKGROUND_PROCESS_TOOL_SCHEMA,
)
from qai.platform.tool_docs import (
    AVAILABLE_TOOLS_SECTION,
    PREFER_DEDICATED_TOOLS_SECTION,
    SHELL_ALIAS_DESCRIPTION,
    SHELL_NOTES_SECTION,
    WORKDIR_GUIDANCE_SECTION,
)


def test_shared_exec_fragments_are_not_repeated() -> None:
    for fragment in (
        AVAILABLE_TOOLS_SECTION,
        PREFER_DEDICATED_TOOLS_SECTION,
        WORKDIR_GUIDANCE_SECTION,
        SHELL_NOTES_SECTION,
    ):
        assert fragment not in BACKGROUND_PROCESS_TOOL_DESCRIPTION
    props = BACKGROUND_PROCESS_TOOL_SCHEMA["function"]["parameters"]["properties"]
    assert props["shell"]["description"] != SHELL_ALIAS_DESCRIPTION
    assert "`exec`" in props["shell"]["description"]


def test_description_points_to_exec_and_keeps_its_own_contract() -> None:
    d = BACKGROUND_PROCESS_TOOL_DESCRIPTION
    assert "described for `exec`" in d
    for must_keep in (
        "# When to use it",
        "# Collecting the outcome",
        "# Actions",
        "`ready`",
        "`wait`",
    ):
        assert must_keep in d


def test_parameter_structure_is_frozen() -> None:
    fn = BACKGROUND_PROCESS_TOOL_SCHEMA["function"]
    params = fn["parameters"]
    shape = {
        k: {x: y for x, y in v.items() if x != "description"}
        for k, v in params["properties"].items()
    }
    assert fn["name"] == "background_process"
    assert params["required"] == ["action"]
    assert shape == {
        "action": {
            "enum": ["start", "list", "status", "logs", "wait", "stop", "restart"],
            "type": "string",
        },
        "command": {"type": "string"},
        "description": {"type": "string"},
        "id": {"pattern": "^bgp", "type": "string"},
        "ready": {
            "properties": {
                "pattern": {"type": "string"},
                "port": {"maximum": 65535, "minimum": 1, "type": "integer"},
                "timeout": {"minimum": 1, "type": "integer"},
            },
            "type": "object",
        },
        "shell": {"enum": ["auto", "cmd", "powershell", "sh", "bash"], "type": "string"},
        "timeout_s": {"minimum": 1, "type": "number"},
        "workdir": {"type": "string"},
    }
    assert set(params) == {"type", "required", "properties"}


def test_schema_is_smaller_than_before_the_dedup() -> None:
    # Was 8,521 bytes before; guards against the fragments creeping back.
    assert len(json.dumps(BACKGROUND_PROCESS_TOOL_SCHEMA).encode()) < 5200
