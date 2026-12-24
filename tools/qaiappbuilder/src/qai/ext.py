# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""appbuilder-only names for user extensions.

An extension written for both appbuilder and ModelBuilder (MB) must NOT import
this module at the top level: it does not exist on MB. Import it lazily, inside
the appbuilder branch::

    def wire_into_chat(ctx, services):
        ctx.register_chat_tool("demo_echo", echo, schema=SCHEMA)
        if getattr(ctx, "host_name", None) == "x_appbuilder":
            from qai.ext import ActionResult

            ctx.register_action("hello", lambda call: ActionResult(message="hi"))

Everything else an extension needs comes from ``ctx`` (MB's contract). The
names exported here are part of appbuilder's extension API; renaming or
removing one is a breaking change.
"""

from __future__ import annotations

from qai.platform.user_extensions.host import (
    HOST_NAME,
    ActionCall,
    ActionResult,
    ExtensionError,
    ExtensionPhaseError,
    UnsupportedMemberError,
)

__all__ = [
    "HOST_NAME",
    "ActionCall",
    "ActionResult",
    "ExtensionError",
    "ExtensionPhaseError",
    "UnsupportedMemberError",
]
