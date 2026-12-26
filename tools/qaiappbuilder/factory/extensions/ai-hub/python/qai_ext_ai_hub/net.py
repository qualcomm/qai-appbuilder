# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""TLS for the AI Hub SDK on networks that re-sign HTTPS traffic.

Such networks install their own root certificate in the system store. The SDK
(requests, and botocore for uploads) only trusts its bundled roots, and Python
3.13 additionally rejects CA certificates without a key usage extension.

While this extension is calling the SDK, the SDK's connections therefore also
trust the system store and do not apply ``VERIFY_X509_STRICT``. The certificate
chain and the host name are still verified. Other HTTPS clients are not touched;
other users of qai_hub in this process share the setting only while such a call
is in progress.
"""

from __future__ import annotations

import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

_lock = threading.Lock()
_active = 0
_installed = False


def ssl_context() -> ssl.SSLContext:
    context = create_urllib3_context()
    context.load_default_certs()
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return context


class _SystemTrustAdapter(HTTPAdapter):
    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["ssl_context"] = ssl_context()
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy: str, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = ssl_context()
        return super().proxy_manager_for(proxy, **kwargs)


def _wrap_session(original: Any) -> Any:
    def factory(*args: Any, **kwargs: Any) -> Any:
        session = original(*args, **kwargs)
        if _active:
            retries = session.get_adapter("https://").max_retries
            session.mount("https://", _SystemTrustAdapter(max_retries=retries))
        return session

    return factory


def _wrap_s3(original: Any) -> Any:
    def factory(*args: Any, **kwargs: Any) -> Any:
        client = original(*args, **kwargs)
        if _active:
            context = ssl_context()
            http = client._endpoint.http_session
            http._get_ssl_context = lambda: context
            http._manager.connection_pool_kw["ssl_context"] = context
        return client

    return factory


def _install() -> None:
    global _installed  # noqa: PLW0603 - one instance per process
    from qai_hub import api_utils, public_rest_api, s3_transfer  # noqa: PLC0415 - lazy: heavy or load-order dependent
    from qai_hub.util import session  # noqa: PLC0415 - lazy: heavy or load-order dependent

    for module in (session, public_rest_api, api_utils):
        for name in ("create_session", "create_external_session"):
            if hasattr(module, name):
                setattr(module, name, _wrap_session(getattr(module, name)))
    s3_transfer._build_client = _wrap_s3(s3_transfer._build_client)
    _installed = True


@contextmanager
def system_trust() -> Iterator[None]:
    global _active  # noqa: PLW0603 - one instance per process
    with _lock:
        if not _installed:
            _install()
        _active += 1
    try:
        yield
    finally:
        with _lock:
            _active -= 1
