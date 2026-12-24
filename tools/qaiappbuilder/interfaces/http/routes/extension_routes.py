# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Front-end files of user extensions: ``/api/ext/<extension>/_ui/<file>``.

Extension HTTP APIs are ordinary FastAPI routers the extension registers with
``ctx.register_router`` (mounted by ``apps/api/_user_extensions_http.py``,
inserted BEFORE this catch-all). This catch-all only serves the files of the
extension's ``frontend/`` directory, and answers 404 for anything else under
``/api/ext/`` that no extension router claimed.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

if TYPE_CHECKING:  # pragma: no cover
    from apps.api.di import Container

__all__ = ["build_router"]

_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]

#: ``/api/ext/<name>/_ui/<file>``: the extension's front end.
_UI_PREFIX = "_ui/"
#: Explicit types: the OS registry can map ``.js`` to ``text/plain``, which the
#: browser refuses for ES modules.
_UI_TYPES: dict[str, str] = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain",
    ".map": "application/json",
}
_UI_MAX_FILE_BYTES = 5 * 1024 * 1024


def _error(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"type": "ExtensionRouteError", "code": code, "message": message},
        headers=extra.get("headers"),
    )


def build_router(*, container: Container) -> APIRouter:
    router = APIRouter(prefix="/api/ext", tags=["extensions"])

    @router.api_route("/{extension}/{path:path}", methods=_METHODS)
    async def dispatch(extension: str, path: str, request: Request) -> Response:
        return _dispatch(container, extension, path, request.method)

    return router


def _dispatch(container: Any, extension: str, path: str, method: str) -> Response:
    manager = getattr(container, "user_extensions", None)
    host = getattr(manager, "host", None)
    if host is None:
        return _error(503, "extensions.unavailable", "user extensions are not available")
    method = method.upper()
    if path == _UI_PREFIX.rstrip("/") or path.startswith(_UI_PREFIX):
        return _serve_ui_file(host, extension, path[len(_UI_PREFIX) :], method)
    return _error(
        404, "extensions.route_not_found", f"no route {method} /api/ext/{extension}/{path}"
    )


def _serve_ui_file(  # noqa: PLR0911 - one exit per HTTP outcome
    host: Any, extension: str, rel: str, method: str
) -> Response:
    """One file of the extension's front-end directory (GET / HEAD only).

    Only ``<ext>/frontend`` (the manifest's ``frontend`` directory) is served;
    the resolved file must lie inside it (``..``, absolute paths, links out of
    it are refused with the same 404 as a missing file, so nothing about the
    rest of the extension can be probed).
    """
    if method not in ("GET", "HEAD"):
        return _error(
            405, "extensions.method_not_allowed", "only GET", headers={"Allow": "GET, HEAD"}
        )
    not_found = _error(404, "extensions.route_not_found", "no such file")
    directory: Path | None = host.ui_module_dir(extension)
    if directory is None or not rel or "\x00" in rel:
        return not_found
    try:
        base = directory.resolve()
        target = (directory / rel).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return not_found
        media = _UI_TYPES.get(target.suffix.lower())
        if media is None:
            return not_found  # only known, harmless types are served
        if target.stat().st_size > _UI_MAX_FILE_BYTES:
            return _error(413, "extensions.file_too_large", "file is too large")
    except (OSError, ValueError):
        return not_found
    # Revalidate every time (ETag / Last-Modified come with FileResponse): the
    # module's own relative imports carry no ?v=, so they must not be cached
    # blindly. The entry module URL itself is versioned (?v=), which is what
    # makes the browser load new code after a reload.
    return FileResponse(
        target,
        media_type=media,
        headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"},
    )
