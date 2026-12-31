# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""An expired QAI Service token stays visible until the user signs in again."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from interfaces.http.auth import qai_service_token as tokens
from interfaces.http.routes import auth
from qai.platform.config.settings import AuthSettings


class _Store:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def exists(self, service: str, key: str) -> bool:
        return (service, key) in self.data

    def get(self, service: str, key: str) -> str:
        return self.data[(service, key)]

    def set(self, service: str, key: str, value: str) -> None:
        self.data[(service, key)] = value

    def delete(self, service: str, key: str) -> None:
        del self.data[(service, key)]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Store]:
    fake = _Store()
    monkeypatch.setattr(tokens, "_token", None)
    tokens.set_secret_store(fake)
    yield fake
    tokens.set_secret_store(None)


def _restart(store: _Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tokens, "_token", None)
    tokens.set_secret_store(store)


def test_expiry_survives_restart_and_logout(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert tokens.service_token_status() == ("none", None)

    tokens.store_service_jwt("secret-jwt", 0)

    assert tokens.get_service_jwt() is None
    assert tokens.service_token_status()[0] == "expired"
    assert "secret-jwt" not in str(store.data)
    _restart(store, monkeypatch)
    tokens.clear_service_jwt()
    assert tokens.service_token_status()[0] == "expired"

    tokens.store_service_jwt("new-jwt", 3600)
    assert tokens.service_token_status()[0] == "valid"


def test_only_the_held_token_can_be_rejected(store: _Store) -> None:
    tokens.store_service_jwt("current", 3600)

    tokens.reject_service_jwt("older")
    assert tokens.get_service_jwt() == "current"

    tokens.reject_service_jwt("current")
    assert tokens.get_service_jwt() is None
    assert tokens.service_token_status()[0] == "expired"


def test_logout_with_a_valid_token_leaves_no_marker(store: _Store) -> None:
    tokens.store_service_jwt("current", 3600)

    tokens.clear_service_jwt()

    assert tokens.service_token_status() == ("none", None)
    assert store.data == {}


@pytest.mark.parametrize(("lifetime", "prompt"), [(0, ["login"]), (3600, None)])
def test_login_asks_for_credentials_once_expired(
    store: _Store, tmp_path: Path, lifetime: int, prompt: list[str] | None
) -> None:
    tokens.store_service_jwt("jwt", lifetime)
    app = FastAPI()
    app.include_router(
        auth.build_router(
            settings=AuthSettings(enabled=True), server_port=1, data_root=tmp_path
        )
    )

    response = TestClient(app).get("/auth/login", follow_redirects=False)

    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query.get("prompt") == prompt


def test_signed_out_snapshot_says_the_token_expired(
    store: _Store, tmp_path: Path
) -> None:
    tokens.store_service_jwt("jwt", 0)
    app = FastAPI()
    app.include_router(
        auth.build_router(
            settings=AuthSettings(enabled=True), server_port=1, data_root=tmp_path
        )
    )

    me = TestClient(app).get("/api/auth/me").json()

    assert me["authenticated"] is False
    assert me["service_session_expired"] is True
