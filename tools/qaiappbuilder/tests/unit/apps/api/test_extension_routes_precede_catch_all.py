# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""An extension's routes answer, not the ``/api/ext`` catch-all.

The catch-all is added with ``include_router``. With FastAPI 0.170 it was no
longer recognised there, so extension routes were mounted behind it and every
call answered ``no route GET /api/ext/...``.
"""

from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from apps.api._user_extensions_http import CATCH_ALL_PATH, AppRouterHost

pytestmark = pytest.mark.unit


def test_mounted_route_wins_over_the_included_catch_all() -> None:
    app = FastAPI()
    catch_all = APIRouter(prefix="/api/ext")

    @catch_all.api_route("/{extension}/{path:path}", methods=["GET"])
    def dispatch(extension: str, path: str) -> str:
        return "catch-all"

    app.include_router(catch_all)
    extension_router = APIRouter()

    @extension_router.get("/host")
    def host() -> str:
        return "extension"

    routes = AppRouterHost(app, is_available=lambda _name: True)
    routes.mount("demo", [(extension_router, "/api/ext/demo")])
    client = TestClient(app)

    assert CATCH_ALL_PATH == "/api/ext/{extension}/{path:path}"
    assert client.get("/api/ext/demo/host").json() == "extension"
    assert client.get("/api/ext/demo/other").json() == "catch-all"

    routes.unmount("demo", drain_timeout=1)
    assert client.get("/api/ext/demo/host").json() == "catch-all"
