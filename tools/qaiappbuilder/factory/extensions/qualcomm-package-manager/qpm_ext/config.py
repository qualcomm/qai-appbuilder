# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Runtime configuration for the QSC client.

Everything the client needs from its environment -- the API key, the user id,
the timeout, the proxy, TLS verification and a writable data directory -- is
injected by the extension through :func:`configure`. Nothing here reads a file
in the user's home directory or an environment variable, and the API key is
never stored by this package: it stays in the app's secret store and is read
through a callable on every request, so a change on the settings card takes
effect without a reload.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

# -- constants -------------------------------------------------------------------

APP_NAME = "QPMSkill"
APP_VERSION = "0.1.0"

#: QSC Public API.
QSC_BASE_URL = "https://api.qualcomm.com/softwarecenter/v1"

#: Authentication headers (QSC Public API takes the raw API key, not a Bearer token).
QSC_TOKEN_TYPE = "apikey"  # noqa: S105 - a header value naming the scheme, not a secret
QSC_APP_NAME = "QPMSkill"
QSC_CLIENT_TYPE = "App"

DEFAULT_TIMEOUT = 60  # seconds (the Settings default; the same as the Case Manager)
#: Creating a Standard Request and downloading a diff never wait less than this, whatever the
#: setting says; a longer setting applies to them too.
LONG_CALL_MIN_TIMEOUT = 60
DEFAULT_MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 2  # exponential back-off base: 2**n seconds

#: Async job polling (the service asks for >= 30 s between polls).
ASYNC_POLL_INTERVAL = 30
ASYNC_MAX_WAIT = 600

#: A cr search still Pending after this long is treated as stuck. Healthy lookups finish in well
#: under a minute (customer measured <= 75 s); some CR x build pairs never leave Pending on QSC,
#: and one such CR keeps its whole batch Pending.
SEARCH_STALL_S = 180

#: Consecutive failed polls (each already retried by the client) before a job is given up.
POLL_MAX_CONSECUTIVE_ERRORS = 3


# -- injected environment --------------------------------------------------------


def _empty() -> str:
    return ""


class _Runtime:
    """What the extension injected; defaults make an unconfigured package inert."""

    api_key: Callable[[], str] = staticmethod(_empty)
    user_id: Callable[[], str] = staticmethod(_empty)
    timeout: Callable[[], int] = staticmethod(lambda: DEFAULT_TIMEOUT)
    proxy_url: Callable[[], str | None] = staticmethod(lambda: None)
    ssl_verify: Callable[[], bool] = staticmethod(lambda: True)
    data_dir: Callable[[], Path] | None = None


_rt = _Runtime()


def configure(
    *,
    api_key: Callable[[], str] | None = None,
    user_id: Callable[[], str] | None = None,
    timeout: Callable[[], int] | None = None,
    proxy_url: Callable[[], str | None] | None = None,
    ssl_verify: Callable[[], bool] | None = None,
    data_dir: Callable[[], Path] | None = None,
) -> None:
    """Install the environment. Each argument is a zero-argument callable that is
    called on every use, never cached, so settings changes apply immediately."""
    if api_key is not None:
        _rt.api_key = api_key
    if user_id is not None:
        _rt.user_id = user_id
    if timeout is not None:
        _rt.timeout = timeout
    if proxy_url is not None:
        _rt.proxy_url = proxy_url
    if ssl_verify is not None:
        _rt.ssl_verify = ssl_verify
    if data_dir is not None:
        _rt.data_dir = data_dir


def reset() -> None:
    """Forget everything injected (extension unload, tests)."""
    global _rt  # noqa: PLW0603 - replaced wholesale so no stale callable survives
    _rt = _Runtime()


# -- readers ---------------------------------------------------------------------


def _text(getter: Callable[[], str]) -> str:
    try:
        return str(getter() or "").strip()
    except Exception:  # noqa: BLE001 - e.g. no secret store: behave as "not configured"
        return ""


def read_api_key() -> str:
    """The QSC API key, or ``""`` when the user has not entered one."""
    return _text(_rt.api_key)


def read_user_id() -> str:
    """The user's own id (used to list their own Standard Requests), or ``""``."""
    return _text(_rt.user_id)


def read_timeout() -> int:
    """HTTP timeout in seconds."""
    try:
        value = int(_rt.timeout())
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def long_call_timeout() -> int:
    """The wait for the calls that must not be cut short: ``max(setting, 60)`` seconds."""
    return max(read_timeout(), LONG_CALL_MIN_TIMEOUT)


def read_max_retries() -> int:
    return DEFAULT_MAX_RETRIES


def api_key_ok() -> bool:
    return bool(read_api_key())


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


def config_dir() -> Path:
    """Writable directory for the local ledger: the extension's data directory.

    Falls back to a temporary directory only when the package runs without a host
    (unit tests), so it never writes into the user's home directory.
    """
    if _rt.data_dir is not None:
        path = Path(_rt.data_dir())
    else:
        path = Path(tempfile.gettempdir()) / "qpm_extension_unconfigured"
    path.mkdir(parents=True, exist_ok=True)
    return path
