# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The HTTP Stop routes tell the dispatcher the stop came from the user - first."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from interfaces.http.routes.background_process import build_router

pytestmark = pytest.mark.unit


def _client(events: list[tuple[str, str]]) -> TestClient:
    class _Manager:
        async def stop(self, process_id: str) -> Any:
            events.append(("stop", process_id))
            return None

        async def list(self, *, session_id: str | None = None) -> list[Any]:
            return [SimpleNamespace(id="bgp_1"), SimpleNamespace(id="bgp_2")]

        async def stop_session(self, session_id: str) -> None:
            events.append(("stop_session", session_id))

    dispatcher = SimpleNamespace(mark_user_stopped=lambda pid: events.append(("mark", pid)))
    container = SimpleNamespace(
        background_process=SimpleNamespace(manager=_Manager()),
        chat=SimpleNamespace(background_job_dispatcher=dispatcher),
    )
    app = FastAPI()
    app.include_router(build_router(container=container))  # type: ignore[arg-type]
    return TestClient(app)


def test_stopping_one_process_marks_it_before_it_is_stopped() -> None:
    events: list[tuple[str, str]] = []

    _client(events).post("/api/background_process/bgp_9/stop")

    assert events == [("mark", "bgp_9"), ("stop", "bgp_9")]


def test_stopping_a_session_marks_each_of_its_processes_first() -> None:
    events: list[tuple[str, str]] = []

    response = _client(events).post("/api/background_process/session/conv-1/stop")

    assert response.status_code == 200
    assert events == [("mark", "bgp_1"), ("mark", "bgp_2"), ("stop_session", "conv-1")]
