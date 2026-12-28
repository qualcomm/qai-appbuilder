# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Agent tools: aihub_query, aihub_download, aihub_run, modelhub_query, modelhub_download."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .errors import HubError
from .service import TARGET_RUNTIMES, Service, looks_like_path
from .tasks import FINISHED

MAX_WAIT_S = 60
#: the app ends the turn at the third identical call in a row, whatever it returns
STILL_RUNNING = (
    "Still running. You may wait ONCE more in this answer; a third identical call "
    "ends your turn. After that, give the user the task id and stop."
)
_SITE = {
    "type": "string",
    "enum": ["china", "global"],
    "description": "Omit to use the default site.",
}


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
    "aihub_query": _schema(
        "aihub_query",
        "Read Qualcomm AI Hub: target devices, the account's models, or the state of tasks. "
        "Uses the API token saved in the app; load the skill 'ai-hub' before the first use.",
        {
            "what": {"type": "string", "enum": ["devices", "models", "tasks", "task"]},
            "site": _SITE,
            "task_id": {"type": "string", "description": "what=task"},
            "wait_seconds": {
                "type": "integer",
                "description": "what=task: wait up to this long (max 60) for the task to finish.",
            },
            "q": {
                "type": "string",
                "description": "what=models or tasks: search id, name or device.",
            },
            "page": {"type": "integer"},
            "show_intermediate": {"type": "boolean"},
        },
        ["what"],
    ),
    "aihub_download": _schema(
        "aihub_download",
        "Download a model of the AI Hub account (e.g. a compile result) to the download folder. "
        "Returns a task; its output.file is the saved path.",
        {"model_id": {"type": "string"}, "site": _SITE},
        ["model_id"],
    ),
    "aihub_run": _schema(
        "aihub_run",
        "Compile or profile a model on an AI Hub cloud device. Local files are UPLOADED to AI Hub. "
        "Returns a task id at once; follow it with aihub_query what=task.",
        {
            "action": {"type": "string", "enum": ["compile", "profile"]},
            "model": {
                "type": "string",
                "description": "A model id of the account, or a file inside the download folder.",
            },
            "device": {
                "type": "string",
                "description": "Exact device name from aihub_query what=devices.",
            },
            "site": _SITE,
            "name": {"type": "string", "description": "Optional readable model name."},
            "target_runtime": {"type": "string", "enum": list(TARGET_RUNTIMES)},
            "input_specs": {
                "type": "string",
                "description": "Input shapes, e.g. image:1,3,224,224 (required for PyTorch).",
            },
        },
        ["action", "model", "device"],
    ),
    "modelhub_query": _schema(
        "modelhub_query",
        "Read the public prebuilt models of Qualcomm AI Hub (no account needed): search models, "
        "list the packages of one model, or follow a download. "
        "Load the skill 'ai-hub' first.",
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
    "modelhub_download": _schema(
        "modelhub_download",
        "Download one package of a public AI Hub model and unpack it into the model folder. "
        "Returns a task; follow it with modelhub_query what=task.",
        {
            "model_id": {"type": "string"},
            "file": {"type": "string", "description": "`file` from what=packages."},
        },
        ["model_id", "file"],
    ),
}


def confine(service: Service, model: str) -> str:
    """The agent may only upload from the model workspace, the download or the extension data folder."""
    if not looks_like_path(model):
        return model
    path = Path(model).expanduser().resolve()
    folders = (service.settings.model_workspace(), service.settings.download_dir(), service.data_dir)
    roots = tuple(folder.resolve() for folder in folders)
    if not any(path.is_relative_to(root) for root in roots):
        raise HubError(
            "path_not_allowed",
            f"Only files under {roots[0]} can be uploaded from chat. Ask the user to move the file "
            "there, or to submit it from the AI Hub toolbar.",
        )
    return str(path)


def _query(service: Service, args: dict[str, Any]) -> Any:
    what = args.get("what")
    if what == "devices":
        return service.devices(args.get("site"))
    if what == "models":
        return service.models(
            args.get("site"),
            refresh=True,
            q=str(args.get("q") or ""),
            page=int(args.get("page") or 1),
            show_intermediate=bool(args.get("show_intermediate")),
        )
    if what == "tasks":
        return service.task_list(
            args.get("site"),
            q=str(args.get("q") or ""),
            page=int(args.get("page") or 1),
            page_size=20,
        )
    if what == "task":
        deadline = time.monotonic() + min(max(int(args.get("wait_seconds") or 0), 0), MAX_WAIT_S)
        while True:
            task = service.task(str(args.get("task_id") or ""))
            if task["state"] in FINISHED:
                return task
            if time.monotonic() >= deadline:
                return {**task, "next": STILL_RUNNING}
            time.sleep(min(5.0, max(deadline - time.monotonic(), 0.1)))
    raise HubError("invalid_request", "what must be devices, models, tasks or task.")


def _run(service: Service, args: dict[str, Any]) -> Any:
    return service.submit(
        str(args.get("action") or ""),
        site=args.get("site"),
        model=confine(service, str(args.get("model") or "").strip()),
        device=str(args.get("device") or ""),
        name=str(args.get("name") or ""),
        target_runtime=str(args.get("target_runtime") or ""),
        input_specs=args.get("input_specs"),
    )


def _download(service: Service, args: dict[str, Any]) -> Any:
    return service.download(args.get("site"), str(args.get("model_id") or ""))


def _hub_query(service: Any, args: dict[str, Any]) -> Any:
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
    raise HubError("invalid_request", "what must be models, packages, tasks or task.")


def _hub_download(service: Any, args: dict[str, Any]) -> Any:
    return service.download(str(args.get("model_id") or ""), str(args.get("file") or ""))


def register(ctx: Any, service: Service) -> tuple[str, ...]:
    def handler(work: Callable[[Any, dict[str, Any]], Any], target: Any) -> Any:
        async def call(request: Any) -> dict[str, Any]:
            try:
                data = await asyncio.to_thread(work, target, dict(request.arguments))
            except HubError as exc:
                return {"ok": False, "error_code": exc.code, "error_message": exc.message}
            except (TypeError, ValueError):
                return {
                    "ok": False,
                    "error_code": "invalid_request",
                    "error_message": "Invalid arguments.",
                }
            return {"ok": True, "data": data}

        return call

    for name, work, target in (
        ("aihub_query", _query, service),
        ("aihub_download", _download, service),
        ("aihub_run", _run, service),
        ("modelhub_query", _hub_query, service.hub),
        ("modelhub_download", _hub_download, service.hub),
    ):
        ctx.register_chat_tool(name, handler(work, target), schema=SCHEMAS[name])
    return tuple(SCHEMAS)
