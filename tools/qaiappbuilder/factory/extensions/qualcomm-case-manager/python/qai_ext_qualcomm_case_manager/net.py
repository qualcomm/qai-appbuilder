# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR0917 - urllib redirect_request has a fixed signature; open_url refuses anything but https

"""The one place that opens network connections.

HTTPS only, the app's proxy and TLS setting apply, and redirects are never
followed (so an Authorization header cannot be carried to another host).
"""

from __future__ import annotations

import ssl
import sys
import urllib.request
from typing import Any

from . import config


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not config.read_ssl_verify():
        # the app's own setting (TLS-intercepting gateway); on unless the user turned it off
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def build_opener() -> urllib.request.OpenerDirector:
    handlers: list[Any] = [urllib.request.HTTPSHandler(context=_ssl_context()), _NoRedirect()]
    proxy = config.read_proxy_url()
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def uses_pac() -> bool:
    """Whether Windows is set to find its proxy with a script (PAC), which urllib does not read."""
    if sys.platform != "win32":
        return False
    import winreg  # noqa: PLC0415 - Windows only

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            return bool(winreg.QueryValueEx(key, "AutoConfigURL")[0])
    except OSError:
        return False


def open_url(request: urllib.request.Request, timeout: float):
    """Open ``request`` (HTTPS only) and return the response context manager."""
    if not request.full_url.lower().startswith("https://"):
        raise ValueError("only https:// URLs are allowed")
    return build_opener().open(request, timeout=timeout)  # nosemgrep
