# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The one place that opens network connections.

Every request in this package goes through :func:`open_url`, so the app's proxy
and its TLS-verification setting apply to the QSC API and to the pre-signed
download links alike. The proxy URL may embed credentials and is never logged.
"""

from __future__ import annotations

import ssl
import urllib.request
from typing import Any

from . import config


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not config.read_ssl_verify():
        # The app's own setting (for networks with a TLS-intercepting gateway);
        # verification stays on unless the user turned it off for the whole app.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def build_opener() -> urllib.request.OpenerDirector:
    """An opener honouring the app's proxy and TLS settings *right now*."""
    handlers: list[Any] = [urllib.request.HTTPSHandler(context=_ssl_context())]
    proxy = config.read_proxy_url()
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def open_url(request: urllib.request.Request | str, timeout: float):
    """Open ``request`` (HTTPS only) and return the response context manager."""
    url = request if isinstance(request, str) else request.full_url
    if not url.lower().startswith("https://"):
        raise ValueError("only https:// URLs are allowed")
    return build_opener().open(request, timeout=timeout)  # nosemgrep
