# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Tpl Title: one read-only tool. The buttons are in frontend/."""

from __future__ import annotations

import json
from typing import Any

_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "tpl_ext_count",
        "description": "Count the words and characters of a text. Returns JSON.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Text to count"}},
            "required": ["text"],
        },
    },
}


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    async def tpl_ext_count(request: Any) -> str:
        text = str(request.arguments.get("text", ""))
        return json.dumps({"words": len(text.split()), "characters": len(text)})

    ctx.register_chat_tool("tpl_ext_count", tpl_ext_count, schema=_SCHEMA)
    return ("tpl_ext_count",)
