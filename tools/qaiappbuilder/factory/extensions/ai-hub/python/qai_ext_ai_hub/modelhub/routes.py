# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``/api/ext/ai-hub/hub``. Plain ``def`` handlers: they block, so they run in a thread."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..errors import HubError
from .service import Service


class DownloadRequest(BaseModel):
    model_id: str
    file: str


def _reply(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except HubError as exc:
        body = {"type": "AiHubError", "code": exc.code, "message": exc.message}
        return JSONResponse(body, status_code=exc.status)


def add_routes(router: APIRouter, service: Service) -> None:
    """Added to the extension's router: the host refuses an included sub-router."""

    @router.get("/hub/releases")
    def releases() -> Any:
        return _reply(service.releases)

    @router.get("/hub/models")
    def models(
        q: str = "", use_case: str = "", page: int = 1, page_size: int = 10, refresh: bool = False
    ) -> Any:
        return _reply(
            lambda: service.models(
                q=q, use_case=use_case, page=page, page_size=page_size, refresh=refresh
            )
        )

    @router.get("/hub/models/{model_id}/packages")
    def packages(model_id: str, chipset: str = "") -> Any:
        return _reply(lambda: service.packages(model_id, chipset))

    @router.post("/hub/downloads")
    def download(body: DownloadRequest) -> Any:
        return _reply(lambda: service.download(body.model_id, body.file))

    @router.get("/hub/tasks")
    def tasks(q: str = "", page: int = 1, page_size: int = 10) -> Any:
        return _reply(lambda: service.task_list(q, page, page_size))

    @router.get("/hub/tasks/{task_id}")
    def task(task_id: str) -> Any:
        return _reply(lambda: service.task(task_id))

    @router.post("/hub/tasks/{task_id}/cancel")
    def cancel(task_id: str) -> Any:
        return _reply(lambda: service.cancel(task_id))

    @router.delete("/hub/tasks")
    def clear_tasks() -> Any:
        return _reply(service.delete_tasks)

    @router.delete("/hub/tasks/{task_id}")
    def delete_task(task_id: str) -> Any:
        return _reply(lambda: service.delete_tasks(task_id))
