# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``/api/ext/ai-hub``. Plain ``def`` handlers: the SDK blocks, so they run in a thread."""

from __future__ import annotations

import platform
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .errors import HubError
from .file_dialog import pick_file, pick_folder
from .modelhub.catalog import detect_chipset
from .modelhub.routes import add_routes as add_hub_routes
from .service import COMPILE_SUFFIXES, DATASET_SUFFIXES, PROFILE_SUFFIXES, Service
from .sites import SITES


class JobRequest(BaseModel):
    model: str
    device: str
    site: str | None = None
    name: str = ""
    target_runtime: str = ""
    input_specs: str = ""


class DownloadRequest(BaseModel):
    model_id: str
    site: str | None = None


class PickRequest(BaseModel):
    kind: str


class FolderRequest(BaseModel):
    initial: str = ""


def _reply(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except HubError as exc:
        body = {"type": "AiHubError", "code": exc.code, "message": exc.message}
        return JSONResponse(body, status_code=exc.status)


def build_router(service: Service) -> APIRouter:
    router = APIRouter()
    if service.hub:
        add_hub_routes(router, service.hub)

    @router.get("/host")
    def host() -> Any:
        return {
            "arch": platform.machine(),
            "default_site": service.settings.site(),
            "download_dir": service.settings.download_dir().as_posix(),
            "has_token": {site: bool(service.settings.token(site)) for site in SITES},
            "chipset": detect_chipset(),
            "release": service.hub.host()["release"] if service.hub else "",
        }

    @router.get("/check")
    def check(site: str = "") -> Any:
        return _reply(lambda: service.check_token(site))

    @router.get("/devices")
    def devices(site: str = "") -> Any:
        return _reply(lambda: {"devices": service.devices(site)})

    @router.get("/models")
    def models(  # noqa: PLR0917 - FastAPI query parameters
        site: str = "",
        q: str = "",
        type: str = "",
        show_intermediate: bool = False,
        page: int = 1,
        page_size: int = 20,
        refresh: bool = False,
    ) -> Any:
        return _reply(
            lambda: service.models(
                site,
                refresh=refresh,
                q=q,
                model_type=type,
                show_intermediate=show_intermediate,
                page=page,
                page_size=page_size,
            )
        )

    @router.post("/pick-file")
    def pick(body: PickRequest) -> Any:
        kinds = {"compile": COMPILE_SUFFIXES, "dataset": DATASET_SUFFIXES}
        suffixes = kinds.get(body.kind, PROFILE_SUFFIXES)
        folder = service.settings.download_dir()
        return _reply(
            lambda: {"path": pick_file(suffixes, str(folder) if folder.is_dir() else "")}
        )

    @router.post("/pick-folder")
    def pick_dir(body: FolderRequest) -> Any:
        current = Path(body.initial) if body.initial else service.settings.download_dir()
        initial = str(current) if current.is_dir() else ""

        def work() -> dict[str, str]:
            chosen = pick_folder(initial)
            return {"path": Path(chosen).as_posix() if chosen else ""}

        return _reply(work)

    @router.post("/compile")
    def compile_model(body: JobRequest) -> Any:
        return _reply(lambda: service.submit("compile", **body.model_dump()))

    @router.post("/profile")
    def profile_model(body: JobRequest) -> Any:
        return _reply(lambda: service.submit("profile", **body.model_dump()))

    @router.post("/downloads")
    def download(body: DownloadRequest) -> Any:
        return _reply(lambda: service.download(body.site, body.model_id))

    @router.get("/tasks")
    def tasks(
        site: str | None = None, q: str = "", kind: str = "", page: int = 1, page_size: int = 10
    ) -> Any:
        return _reply(
            lambda: service.task_list(site, q=q, kind=kind, page=page, page_size=page_size)
        )

    @router.delete("/tasks")
    def clear_tasks(site: str | None = None) -> Any:
        return _reply(lambda: service.delete_tasks(site=site))

    @router.delete("/tasks/{task_id}")
    def delete_task(task_id: str) -> Any:
        return _reply(lambda: service.delete_tasks(task_id))

    @router.post("/tasks/notices")
    def notices() -> Any:
        return _reply(service.notices)

    @router.get("/tasks/{task_id}/report")
    def report(task_id: str) -> Any:
        return _reply(lambda: service.report(task_id))

    @router.get("/tasks/{task_id}")
    def task(task_id: str) -> Any:
        return _reply(lambda: service.task(task_id))

    return router
