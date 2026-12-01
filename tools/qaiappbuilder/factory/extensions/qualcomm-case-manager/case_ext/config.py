# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Runtime configuration injected by the extension.

Credentials stay in the app's secret store and are read through callables on
every use, so a change in Settings applies without a reload. The API host is a
constant: it cannot be configured, so credentials can never be sent elsewhere.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

#: Fixed Case API root (80-PM935-1 Rev. H, section 2.1).
API_ROOT = "https://apigwx-op.qualcomm.com/dvc/v1/sf/caseapi/v1/api"
DEFAULT_TIMEOUT = 60


def _empty() -> str:
    return ""


class _Runtime:
    username: Callable[[], str] = staticmethod(_empty)
    password: Callable[[], str] = staticmethod(_empty)
    timeout: Callable[[], int] = staticmethod(lambda: DEFAULT_TIMEOUT)
    proxy_url: Callable[[], str | None] = staticmethod(lambda: None)
    ssl_verify: Callable[[], bool] = staticmethod(lambda: True)
    data_dir: Callable[[], Path] | None = None


_rt = _Runtime()


def configure(
    *,
    username: Callable[[], str] | None = None,
    password: Callable[[], str] | None = None,
    timeout: Callable[[], int] | None = None,
    proxy_url: Callable[[], str | None] | None = None,
    ssl_verify: Callable[[], bool] | None = None,
    data_dir: Callable[[], Path] | None = None,
) -> None:
    if username is not None:
        _rt.username = username
    if password is not None:
        _rt.password = password
    if timeout is not None:
        _rt.timeout = timeout
    if proxy_url is not None:
        _rt.proxy_url = proxy_url
    if ssl_verify is not None:
        _rt.ssl_verify = ssl_verify
    if data_dir is not None:
        _rt.data_dir = data_dir


def reset() -> None:
    global _rt  # noqa: PLW0603 - replaced wholesale so no stale callable survives
    _rt = _Runtime()


def _text(getter: Callable[[], str]) -> str:
    try:
        return str(getter() or "").strip()
    except Exception:  # noqa: BLE001 - e.g. no secret store: "not configured"
        return ""


def read_username() -> str:
    return _text(_rt.username)


def read_password() -> str:
    # not stripped: a password may legitimately start or end with a space
    try:
        return str(_rt.password() or "")
    except Exception:  # noqa: BLE001
        return ""


def credentials_ok() -> bool:
    return bool(read_username() and read_password())


def read_timeout() -> int:
    try:
        value = int(_rt.timeout())
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def read_proxy_url() -> str | None:
    """The app's proxy URL. It may embed credentials: never log it."""
    try:
        return _rt.proxy_url() or None
    except Exception:  # noqa: BLE001
        return None


def read_ssl_verify() -> bool:
    try:
        return bool(_rt.ssl_verify())
    except Exception:  # noqa: BLE001
        return True


def data_dir() -> Path:
    """Writable data directory (drafts, receipts)."""
    if _rt.data_dir is not None:
        path = Path(_rt.data_dir())
    else:
        path = Path(tempfile.gettempdir()) / "case_extension_unconfigured"
    path.mkdir(parents=True, exist_ok=True)
    return path
