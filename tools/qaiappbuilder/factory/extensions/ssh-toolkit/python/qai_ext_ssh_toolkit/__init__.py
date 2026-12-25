# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""SSH toolkit: work with a remote host over SSH.

``ssh.py`` is the connection layer every feature builds on. Deploying QAI
Appbuilder (``deploy.py`` / ``releases.py`` / ``routes.py``) is the first one.
"""

from __future__ import annotations

from typing import Any

_services: Any = None


def build_services(ctx: Any) -> Any:
    global _services
    from .routes import Services

    _services = Services.build(ctx)
    ctx.register_router(_router, prefix=f"/api/ext/{ctx.name}")
    return _services


def _router(services: Any, ctx: Any) -> Any:
    from .routes import build_router

    return build_router(services)


async def on_shutdown(ctx: Any) -> None:
    if _services is not None:
        await _services.ssh.close()
