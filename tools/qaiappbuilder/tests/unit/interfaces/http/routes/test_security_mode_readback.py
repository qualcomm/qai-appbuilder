# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``GET /api/security/policy`` reports the security master switch.

``PUT /api/security/mode`` was write-only: a client that reloaded could not tell
``permissive`` from ``enforcing`` and had to guess. The real routes, runtime-state
service and forge_config persistence are used here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from apps.api._runtime_config_store import ForgeRuntimeStatePersistence
from interfaces.http.routes.security._dto import _persist_overview_state
from interfaces.http.routes.security._policy import _register_policy_routes
from qai.platform.config.settings import Settings
from qai.security.application.security_runtime_state import SecurityRuntimeStateService
from qai.security.domain.entities import Policy

pytestmark = pytest.mark.unit


class _PolicyRepository:
    async def load(self) -> Policy:
        return Policy(version=1, updated_at=datetime.now(UTC), rules=())


def _boot(root: Path) -> TestClient:
    """Start the policy routes on ``root``; a second call is a restart."""
    container = SimpleNamespace(
        settings=Settings(),
        data_paths=SimpleNamespace(root=root),
        security=SimpleNamespace(
            security_runtime_state=SecurityRuntimeStateService(
                persistence=ForgeRuntimeStatePersistence(data_root=root)
            ),
            policy_repository=_PolicyRepository(),
            native_file_guard=None,
        ),
    )
    router = APIRouter(prefix="/api/security")
    _register_policy_routes(router, container=container)
    app = FastAPI()
    app.state.container = container
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize("mode", ["enforcing", "permissive", "disabled"])
def test_policy_reports_the_mode_that_was_set(tmp_path: Path, mode: str) -> None:
    client = _boot(tmp_path)
    assert client.put("/api/security/mode", json={"mode": mode}).status_code == 200

    assert client.get("/api/security/policy").json()["security_mode"] == mode


@pytest.mark.parametrize("mode", ["enforcing", "permissive", "disabled"])
def test_policy_reports_the_mode_after_a_restart(tmp_path: Path, mode: str) -> None:
    _boot(tmp_path).put("/api/security/mode", json={"mode": mode})

    assert _boot(tmp_path).get("/api/security/policy").json()["security_mode"] == mode


def test_run_mode_sub_switch_keeps_its_own_value(tmp_path: Path) -> None:
    client = _boot(tmp_path)
    client.put("/api/security/mode", json={"mode": "permissive"})

    assert client.get("/api/security/policy").json()["mode"] == "enforce"


def test_guard_switched_off_without_the_mode_reads_as_disabled(tmp_path: Path) -> None:
    """``PUT /policy {"enabled": false}`` writes only the switch, not the mode."""
    client = _boot(tmp_path)
    _persist_overview_state(
        client.app.state.container,
        enabled=False,
        mode=None,
        dynamic_authorization=None,
        no_ui_channels=None,
    )

    assert client.get("/api/security/policy").json()["security_mode"] == "disabled"
