# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The login callback says so when this computer's clock is what failed."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from interfaces.http.routes import auth
from qai.platform.config.settings import AuthSettings


@pytest.mark.parametrize(
    ("error", "about_clock"),
    [
        (jwt.ImmatureSignatureError("iat"), True),
        (jwt.InvalidAudienceError("aud"), False),
    ],
)
def test_callback_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: Exception,
    about_clock: bool,
) -> None:
    async def exchange(*_: Any, **__: Any) -> dict[str, str]:
        return {"id_token": "t", "access_token": "a"}

    def verify(*_: Any, **__: Any) -> None:
        raise error

    monkeypatch.setattr(auth, "_exchange_code", exchange)
    monkeypatch.setattr(auth, "verify_id_token", verify)
    monkeypatch.setitem(
        auth._PENDING_STATES,
        "s",
        {"created_at": time.monotonic(), "code_verifier": "v", "redirect_uri": "r"},
    )
    app = FastAPI()
    app.include_router(
        auth.build_router(
            settings=AuthSettings(enabled=True), server_port=1, data_root=tmp_path
        )
    )

    response = TestClient(app).get("/callback?code=c&state=s")

    assert response.status_code == 401
    assert ("clock" in response.text) is about_clock
