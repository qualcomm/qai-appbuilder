# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Serve the FastAPI routers user extensions register (``ctx.register_router``).

The host's :class:`~qai.platform.user_extensions.RouterHost` port over the app's
route table, modelled on MB ``UserHttpAdapter`` (``_extension_runtime_http.py``):

* only ``APIRoute`` / ``APIWebSocketRoute`` are accepted (a plain Starlette
  ``Route`` / ``Mount`` could not be gated);
* the router is expanded in a throw-away ``FastAPI`` (``include_router`` with the
  prefix) and every ``(method, path)`` is checked against what the app already
  serves -- a clash refuses the whole mount;
* the routes are inserted BEFORE the ``/api/ext/{extension}/{path:path}``
  catch-all (which now only serves front-end files) and therefore before the SPA
  catch-all; each is tagged ``_ext_owner``;
* each route's ``handle`` is wrapped: while the extension is draining or reports
  itself unavailable it answers ``503`` (``extension_revision_draining`` /
  ``extension.unavailable``), otherwise the request holds a lease until its
  response is complete;
* :meth:`AppRouterHost.unmount` marks the owner draining, waits up to
  ``drain_timeout`` for the leases, then removes its routes and drops the cached
  OpenAPI schema.

Login and CSRF are app-wide middleware, so they apply to these routes as to
every other ``/api`` route. Route-table swaps assign a new list (atomic for the
request loop); mount / unmount are called from the extension manager's worker
thread.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, APIWebSocketRoute

from qai.platform.logging import get_logger

__all__ = ["CATCH_ALL_PATH", "AppRouterHost"]

_LOG = get_logger("apps.api.user_extensions_http")

#: The catch-all of ``interfaces/http/routes/extension_routes.py``.
CATCH_ALL_PATH = "/api/ext/{extension}/{path:path}"
_OWNER_ATTR = "_ext_owner"


class _Owner:
    """In-flight request accounting of one extension's routes."""

    def __init__(self) -> None:
        self.active = 0
        self.draining = False
        self.cond = threading.Condition()

    def enter(self) -> bool:
        with self.cond:
            if self.draining:
                return False
            self.active += 1
            return True

    def leave(self) -> None:
        with self.cond:
            self.active -= 1
            self.cond.notify_all()

    def drain(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self.cond:
            self.draining = True
            while self.active > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.cond.wait(left)
        return True


class AppRouterHost:
    """``RouterHost`` over a FastAPI app. ``is_available(name)``: the live availability gate."""

    def __init__(self, app: FastAPI, *, is_available: Callable[[str], bool]) -> None:
        self._app = app
        self._is_available = is_available
        self._owners: dict[str, _Owner] = {}
        self._lock = threading.Lock()

    def mount(self, extension: str, routers: Sequence[tuple[Any, str]]) -> None:
        with self._lock:
            if extension in self._owners:
                raise RuntimeError(f"extension {extension!r} already has mounted routes")
            new_routes: list[Any] = []
            for router, prefix in routers:
                new_routes.extend(self._expand(extension, router, prefix))
            served = self._served(exclude=None)
            seen: set[tuple[str, str]] = set()
            for route in new_routes:
                for key in _keys(route):
                    if key in served or key in seen:
                        raise ValueError(f"{key[0]} {key[1]} is already served by the app")
                    seen.add(key)
            owner = _Owner()
            for route in new_routes:
                setattr(route, _OWNER_ATTR, extension)
                _wrap_handle(route, extension, owner, self._is_available)
            routes = self._app.router.routes
            index = next(
                (i for i, r in enumerate(routes) if any(p == CATCH_ALL_PATH for _m, p in _keys(r))),
                len(routes),
            )
            routes[index:index] = new_routes
            _routes_changed(self._app)
            self._owners[extension] = owner
        _LOG.info("user_extensions.routes_mounted", extension=extension, routes=len(new_routes))

    def unmount(self, extension: str, *, drain_timeout: float) -> None:
        with self._lock:
            owner = self._owners.get(extension)
        if owner is None:
            return
        if not owner.drain(drain_timeout):
            _LOG.warning(
                "user_extensions.routes_drain_timeout", extension=extension, active=owner.active
            )
        with self._lock:
            self._app.router.routes[:] = [
                r for r in self._app.router.routes if getattr(r, _OWNER_ATTR, None) != extension
            ]
            _routes_changed(self._app)
            self._owners.pop(extension, None)
        _LOG.info("user_extensions.routes_unmounted", extension=extension)

    # -- helpers ---------------------------------------------------------------

    def _expand(self, extension: str, router: Any, prefix: str) -> list[Any]:
        if not isinstance(router, APIRouter):
            raise TypeError(
                f"router factory for {prefix!r} returned {type(router).__name__}, "
                "not a FastAPI APIRouter"
            )
        for route in router.routes:
            if not isinstance(route, (APIRoute, APIWebSocketRoute)):
                raise TypeError(
                    f"router {prefix!r}: {type(route).__name__} is not allowed "
                    "(only APIRoute / APIWebSocketRoute, e.g. @router.get / @router.websocket)"
                )
        probe = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        baseline = len(probe.router.routes)
        probe.include_router(router, prefix=prefix, tags=[extension])
        # Newer FastAPI adds one lazy included-router entry instead of copied
        # routes; either way the new entries are what gets inserted and wrapped.
        return list(probe.router.routes[baseline:])

    def _served(self, *, exclude: str | None) -> set[tuple[str, str]]:
        out: set[tuple[str, str]] = set()
        for route in self._app.router.routes:
            if exclude is not None and getattr(route, _OWNER_ATTR, None) == exclude:
                continue
            out.update(k for k in _keys(route) if k[1] != CATCH_ALL_PATH)
        return out


def _routes_changed(app: FastAPI) -> None:
    mark = getattr(app.router, "_mark_routes_changed", None)
    if callable(mark):
        mark()
    app.openapi_schema = None


def _keys(route: Any) -> set[tuple[str, str]]:
    """``(METHOD | "WS", path)`` a route answers; recurses into a lazy included router."""
    # ``effective_route_contexts`` carries the full path of every included route.
    # The raw candidates do not: from FastAPI 0.170 they have no ``path``, which
    # hid the catch-all and mounted extension routes behind it.
    children = getattr(route, "effective_route_contexts", None) or getattr(
        route, "effective_candidates", None
    )
    if callable(children):
        out: set[tuple[str, str]] = set()
        for child in children():
            out.update(_keys(child))
        return out
    # ``path`` keeps the converter (``{path:path}``); ``path_format`` would drop it.
    path = getattr(route, "path", None) or getattr(route, "path_format", None)
    if not path:
        return set()
    if isinstance(getattr(route, "original_route", route), APIWebSocketRoute):
        return {("WS", path)}
    methods = getattr(route, "methods", None) or set()
    return {(m.upper(), path) for m in methods}


def _wrap_handle(
    route: Any, extension: str, owner: _Owner, is_available: Callable[[str], bool]
) -> None:
    original = route.handle

    async def handle(scope: Any, receive: Any, send: Any) -> None:
        refused = None
        if owner.draining:
            refused = ("extension_revision_draining", "the extension is being reloaded or removed")
        elif not is_available(extension):
            refused = ("extension.unavailable", f"extension {extension!r} is not available")
        if refused is None and not owner.enter():
            refused = ("extension_revision_draining", "the extension is being reloaded or removed")
        if refused is not None:
            if scope.get("type") == "websocket":
                await send({"type": "websocket.close", "code": 1013})
                return
            response = JSONResponse(
                status_code=503,
                content={"type": "ExtensionRouteError", "code": refused[0], "message": refused[1]},
            )
            await response(scope, receive, send)
            return
        try:
            await original(scope, receive, send)
        finally:
            owner.leave()

    route.handle = handle
