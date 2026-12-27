# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Agent tools: public_models_query, public_models_download."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from .errors import ModelHubError
from .service import Service
from .tasks import FINISHED

MAX_WAIT_S = 60
#: the app ends the turn at the third identical call in a row, whatever it returns
STILL_RUNNING = (
    "Still running. You may wait ONCE more in this answer; a third identical call "
    "ends your turn. After that, give the user the task id and stop."
)


def _schema(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


SCHEMAS = {
    "public_models_query": _schema(
        "public_models_query",
        "Read the public prebuilt models of Qualcomm AI Hub (no account needed): search models, "
        "list the packages of one model, or follow a download. "
        "Load the skill 'public-models' first.",
        {
            "what": {"type": "string", "enum": ["models", "packages", "tasks", "task"]},
            "q": {"type": "string", "description": "what=models or tasks: search text."},
            "page": {"type": "integer"},
            "model_id": {"type": "string", "description": "what=packages"},
            "chipset": {
                "type": "string",
                "description": "what=packages: omit for this computer's chip, or 'all'.",
            },
            "task_id": {"type": "string", "description": "what=task"},
            "wait_seconds": {
                "type": "integer",
                "description": "what=task: wait up to this long (max 60) for it to finish.",
            },
        },
        ["what"],
    ),
    "public_models_download": _schema(
        "public_models_download",
        "Download one package of a public AI Hub model and unpack it into the model folder. "
        "Returns a task; follow it with public_models_query what=task.",
        {
            "model_id": {"type": "string"},
            "file": {"type": "string", "description": "`file` from what=packages."},
        },
        ["model_id", "file"],
    ),
}


def _query(service: Service, args: dict[str, Any]) -> Any:
    what = args.get("what")
    if what == "models":
        page = int(args.get("page") or 1)
        return service.models(q=str(args.get("q") or ""), page=page, page_size=20)
    if what == "packages":
        chipset = str(args.get("chipset") or "") or service.host()["chipset"]
        chipset = "" if chipset == "all" else chipset
        return service.packages(str(args.get("model_id") or ""), chipset)
    if what == "tasks":
        return service.task_list(str(args.get("q") or ""), int(args.get("page") or 1), 20)
    if what == "task":
        deadline = time.monotonic() + min(max(int(args.get("wait_seconds") or 0), 0), MAX_WAIT_S)
        while True:
            task = service.task(str(args.get("task_id") or ""))
            if task["state"] in FINISHED:
                return task
            if time.monotonic() >= deadline:
                return {**task, "next": STILL_RUNNING}
            time.sleep(min(2.0, max(deadline - time.monotonic(), 0.1)))
    raise ModelHubError("invalid_request", "what must be models, packages, tasks or task.")


def _download(service: Service, args: dict[str, Any]) -> Any:
    return service.download(str(args.get("model_id") or ""), str(args.get("file") or ""))


def register(ctx: Any, service: Service) -> tuple[str, ...]:
    def handler(work: Callable[[Service, dict[str, Any]], Any]) -> Any:
        async def call(request: Any) -> dict[str, Any]:
            try:
                data = await asyncio.to_thread(work, service, dict(request.arguments))
            except ModelHubError as exc:
                return {"ok": False, "error_code": exc.code, "error_message": exc.message}
            except (TypeError, ValueError):
                return {
                    "ok": False,
                    "error_code": "invalid_request",
                    "error_message": "Invalid arguments.",
                }
            return {"ok": True, "data": data}

        return call

    for name, work in (("public_models_query", _query), ("public_models_download", _download)):
        ctx.register_chat_tool(name, handler(work), schema=SCHEMAS[name])
    return tuple(SCHEMAS)
