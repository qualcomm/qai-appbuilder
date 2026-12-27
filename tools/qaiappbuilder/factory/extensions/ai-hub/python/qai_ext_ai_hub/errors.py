# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""One error type for routes and tools. Raw SDK diagnostics are never passed on."""

from __future__ import annotations


class HubError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


_AUTH_MARKERS = (
    "401",
    "403",
    "authenticate",
    "authentication",
    "api token",
    "unauthorized",
    "forbidden",
)


def from_sdk(exc: BaseException) -> HubError:
    """Map an exception raised by qai_hub to a message that is safe to show."""
    if isinstance(exc, HubError):
        return exc
    text = str(exc).lower()
    status = getattr(exc, "status_code", None)
    if status in (401, 403) or (status is None and any(m in text for m in _AUTH_MARKERS)):
        return HubError(
            "auth_failed",
            "AI Hub rejected the API token for this site. "
            "Check it under Settings in the Model Center toolbar.",
            401,
        )
    if "certificate" in text:
        return HubError("tls_failed", "The TLS certificate of AI Hub could not be verified.", 502)
    if type(exc).__name__ == "UserError":
        # raised by the SDK itself for bad arguments, before anything is sent
        return HubError("invalid_request", str(exc)[:500], 400)
    return HubError("upstream_unavailable", "The AI Hub request failed. Please try again.", 502)
