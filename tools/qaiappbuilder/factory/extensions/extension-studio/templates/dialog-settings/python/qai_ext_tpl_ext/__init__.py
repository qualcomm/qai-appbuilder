# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Tpl Title: a tool that saves a note and a route the window reads."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter

_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "tpl_ext_add",
        "description": "Save a short note the user asked to keep.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "The note"}},
            "required": ["text"],
        },
    },
}


def _read(path: Path) -> list[dict[str, str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    path = (getattr(ctx, "data_dir", None) or ctx.data_root / "ext_data" / ctx.name) / "notes.json"

    def add(text: str) -> str:
        note_id = uuid.uuid4().hex[:8]
        path.parent.mkdir(parents=True, exist_ok=True)
        notes = [*_read(path), {"id": note_id, "text": text}]
        path.write_text(json.dumps(notes, ensure_ascii=False), encoding="utf-8")
        ctx.logger.info(f"note saved: {note_id}")
        return f"Note saved.\nnote_id: {note_id}"

    async def tpl_ext_add(request: Any) -> Any:
        text = str(request.arguments.get("text", "")).strip()[:500]
        if not text:
            return {"ok": False, "error_code": "empty", "error_message": "The note is empty."}
        return await asyncio.to_thread(add, text)

    router = APIRouter()

    @router.get("/notes")
    def notes() -> dict[str, Any]:
        return {"notes": _read(path)[-int(ctx.host_settings()["max_items"] or 50):]}

    ctx.register_chat_tool("tpl_ext_add", tpl_ext_add, schema=_SCHEMA)
    ctx.register_router(lambda _services, _ctx: router, prefix=f"/api/ext/{ctx.name}")
    return ("tpl_ext_add",)
