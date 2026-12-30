# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""An ID token is accepted when this computer's clock is a few minutes off."""

from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from interfaces.http.auth import jwt as auth_jwt

_ISSUER = "https://issuer.example"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _SigningKey:
    key = _KEY.public_key()


def _verify(monkeypatch: pytest.MonkeyPatch, issued_in: int) -> dict[str, object]:
    monkeypatch.setattr(auth_jwt, "_get_signing_key", lambda *_: _SigningKey())
    issued = int(time.time()) + issued_in
    token = jwt.encode(
        {"iss": _ISSUER, "aud": "app", "sub": "u", "iat": issued, "exp": issued + 3600},
        _KEY,
        algorithm="RS256",
        headers={"kid": "k"},
    )
    return auth_jwt.verify_id_token(
        token, client_id="app", issuer=_ISSUER, ssl_verify=True
    )


def test_clock_two_minutes_behind_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _verify(monkeypatch, 120)["sub"] == "u"


def test_clock_ten_minutes_behind_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(jwt.ImmatureSignatureError):
        _verify(monkeypatch, 600)
