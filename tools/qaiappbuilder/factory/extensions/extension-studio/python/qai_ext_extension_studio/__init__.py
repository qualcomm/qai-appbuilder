# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Extension Studio: the ``extension_dev`` tool and the routes of its install window.

The assistant edits a DRAFT (``data/extension/drafts/<name>``, never loaded). It cannot install:
``request_install`` only prints an ``install_request`` line, which makes the app open a
window; the install token is created by that window's request and never reaches the model.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel

from . import drafts

_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "extension_dev",
        "description": (
            "Build an AppBuilder extension as a draft. new: copy a template into a draft; "
            "open: copy an installed user extension into a draft; restore: put the version from "
            "before the last update into the draft; "
            "check: static checks, runs "
            "nothing; request_install: ask the user to install (a window opens; this does NOT "
            "install); status: what happened after that; list: drafts and installed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "new", "open", "restore", "check", "request_install", "status", "list",
                    ],
                },
                "name": {"type": "string", "description": "kebab-case extension name"},
                "title": {"type": "string", "description": "Display name (new)"},
                "template": {"type": "string", "enum": list(drafts.TEMPLATES)},
            },
            "required": ["action"],
        },
    },
}


class FrontendError(BaseModel):
    message: str


class InstallOutcome(BaseModel):
    installed: bool
    error: str = ""


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    store = drafts.Drafts(ctx.data_root, ctx.extension_root)

    async def extension_dev(request: Any) -> Any:
        args = request.arguments
        try:
            return await asyncio.to_thread(
                store.run,
                str(args.get("action", "")),
                str(args.get("name", "")),
                title=str(args.get("title", "")),
                template=str(args.get("template", "")),
            )
        except drafts.DraftError as exc:
            return {"ok": False, "error_code": "extension_dev", "error_message": str(exc)}

    router = APIRouter()

    @router.post("/drafts/{name}/stage")
    def stage(name: str) -> dict[str, Any]:
        try:
            return {"ok": True, **store.stage(name)}
        except drafts.DraftError as exc:
            return {"ok": False, "message": str(exc)}

    @router.post("/drafts/{name}/outcome")
    def outcome(name: str, body: InstallOutcome) -> dict[str, Any]:
        try:
            store.record(name, {"installed": body.installed, "error": body.error[:2000]})
        except drafts.DraftError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    @router.post("/frontend-errors/{name}")
    def frontend_error(name: str, body: FrontendError) -> dict[str, Any]:
        try:
            store.frontend_error(name, body.message)
        except drafts.DraftError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    @router.get("/export/{name}")
    def export(name: str) -> Response:
        try:
            data = store.export(name)
        except drafts.DraftError as exc:
            return Response(str(exc), status_code=409, media_type="text/plain; charset=utf-8")
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
        )

    ctx.register_chat_tool("extension_dev", extension_dev, schema=_SCHEMA)
    ctx.register_router(lambda _services, _ctx: router, prefix=f"/api/ext/{ctx.name}")
    return ("extension_dev",)
