# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``/api/ext/public-models``. Plain ``def`` handlers: they block, so they run in a thread."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .errors import ModelHubError
from .folder_dialog import pick_folder
from .service import Service


class DownloadRequest(BaseModel):
    model_id: str
    file: str


class FolderRequest(BaseModel):
    initial: str = ""


def _reply(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except ModelHubError as exc:
        body = {"type": "ModelHubError", "code": exc.code, "message": exc.message}
        return JSONResponse(body, status_code=exc.status)


def build_router(service: Service) -> APIRouter:
    router = APIRouter()

    @router.get("/host")
    def host() -> Any:
        return _reply(service.host)

    @router.get("/releases")
    def releases() -> Any:
        return _reply(service.releases)

    @router.get("/models")
    def models(
        q: str = "", use_case: str = "", page: int = 1, page_size: int = 10, refresh: bool = False
    ) -> Any:
        return _reply(
            lambda: service.models(
                q=q, use_case=use_case, page=page, page_size=page_size, refresh=refresh
            )
        )

    @router.get("/models/{model_id}/packages")
    def packages(model_id: str, chipset: str = "") -> Any:
        return _reply(lambda: service.packages(model_id, chipset))

    @router.post("/downloads")
    def download(body: DownloadRequest) -> Any:
        return _reply(lambda: service.download(body.model_id, body.file))

    @router.get("/tasks")
    def tasks(q: str = "", page: int = 1, page_size: int = 10) -> Any:
        return _reply(lambda: service.task_list(q, page, page_size))

    @router.get("/tasks/{task_id}")
    def task(task_id: str) -> Any:
        return _reply(lambda: service.task(task_id))

    @router.post("/tasks/{task_id}/cancel")
    def cancel(task_id: str) -> Any:
        return _reply(lambda: service.cancel(task_id))

    @router.delete("/tasks")
    def clear_tasks() -> Any:
        return _reply(service.delete_tasks)

    @router.delete("/tasks/{task_id}")
    def delete_task(task_id: str) -> Any:
        return _reply(lambda: service.delete_tasks(task_id))

    @router.post("/pick-folder")
    def pick_dir(body: FolderRequest) -> Any:
        current = Path(body.initial) if body.initial else service.download_dir()
        initial = str(current) if current.is_dir() else ""

        def work() -> dict[str, str]:
            chosen = pick_folder(initial)
            return {"path": Path(chosen).as_posix() if chosen else ""}

        return _reply(work)

    return router
