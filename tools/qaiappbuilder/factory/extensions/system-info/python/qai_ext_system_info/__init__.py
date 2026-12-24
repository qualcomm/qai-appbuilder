# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""System Info extension: one read-only tool, ``system_info``.

Nothing here changes the machine: it only reads CPU, memory, disk and network
state through ``psutil``. Runs on appbuilder and on ModelBuilder (MB); the two
toolbar buttons are in ``frontend/``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from .collect import SECTIONS, collect

_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sections": {
            "type": "array",
            "items": {"type": "string", "enum": list(SECTIONS)},
            "description": (
                "Which parts to read. Omit for the overview (system, cpu, memory, disk, network "
                "and the COUNTS of connections and open ports). Name connections or listening "
                "to get their rows. "
                "system = host name, OS, uptime, battery; cpu; memory; disk = space per drive; "
                "network = interfaces, addresses, traffic; connections = established "
                "connections with remote address and process; listening = open ports and "
                "which are reachable from the network."
            ),
        }
    },
}

_DESCRIPTION = (
    "Read facts about THIS computer (read-only): CPU model, cores and usage; memory and swap; "
    "disk space per drive; network interfaces, IP/MAC addresses and traffic; established network "
    "connections; and listening ports with whether each is reachable from the network or only "
    "from this machine. Use it instead of guessing. Returns JSON."
)

_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {"name": "system_info", "description": _DESCRIPTION, "parameters": _PARAMETERS},
}


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    async def system_info(call: Any) -> str:
        raw = call.arguments.get("sections")
        sections = [str(s) for s in raw] if isinstance(raw, list) else None
        try:
            # psutil blocks (CPU sampling): keep it off the event loop.
            data = await asyncio.to_thread(collect, sections)
        except ImportError as exc:  # psutil missing: say so instead of crashing the turn
            return json.dumps({"error": f"psutil is not available: {exc}"})
        return json.dumps(data, ensure_ascii=False, default=str)

    ctx.register_chat_tool("system_info", system_info, schema=_SCHEMA)
    return ("system_info",)  # MB requires the registered tool names
