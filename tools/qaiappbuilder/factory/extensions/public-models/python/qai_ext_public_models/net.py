# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The only place that opens a connection: the public AI Hub bucket, over verified TLS."""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from typing import Any

from .errors import ModelHubError

BASE = "https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/"
TIMEOUT_S = 30
#: the only other address: the published versions of the model library
VERSIONS_URL = "https://pypi.org/pypi/qai-hub-models/json"


def check_url(url: str) -> str:
    """Addresses come from downloaded manifests; only the public bucket is accepted."""
    if url == VERSIONS_URL:
        return url
    if not isinstance(url, str) or not url.startswith(BASE) or "/../" in url:
        raise ModelHubError("untrusted_url", "The manifest points outside the AI Hub bucket.", 502)
    return url


def _tls_context() -> ssl.SSLContext:
    # Certificates and host names are always verified. Only the extra "strict" rules of
    # Python 3.13 are off: corporate root certificates often lack a key usage extension.
    context = ssl.create_default_context()
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return context


def open_url(url: str, proxy: str | None = None) -> Any:
    """A response to read and close; failures become ModelHubError."""
    handlers: list[Any] = [urllib.request.HTTPSHandler(context=_tls_context())]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"https": proxy, "http": proxy}))
    try:
        response = urllib.request.build_opener(*handlers).open(check_url(url), timeout=TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        # the bucket answers 403 for a file that does not exist
        if exc.code in (403, 404):
            raise ModelHubError("not_found", "Not found in the AI Hub bucket.", 404) from None
        text = f"Download failed (HTTP {exc.code})."
        raise ModelHubError("upstream_unavailable", text, 502) from None
    except (urllib.error.URLError, OSError) as exc:
        # the text of these errors may contain the proxy address: keep it out
        if "certificate" in str(exc).lower():
            text = "The TLS certificate could not be verified."
            raise ModelHubError("tls_failed", text, 502) from None
        raise ModelHubError(
            "upstream_unavailable", "Cannot reach the AI Hub download server.", 502
        ) from None
    check_url(response.geturl())  # after redirects
    return response
