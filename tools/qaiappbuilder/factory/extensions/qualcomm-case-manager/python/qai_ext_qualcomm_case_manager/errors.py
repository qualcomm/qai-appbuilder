# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Errors and output redaction."""

from __future__ import annotations

import re
from typing import Any

from .messages import EN, render

SECRET_KEYS = {"authorization", "proxy-authorization", "password", "presignedurl"}


class CaseError(Exception):
    """A failed or uncertain Case API operation. ``uncertain`` = outcome may be unknown.

    ``message`` is an English template with ``{name}`` placeholders filled from ``params``.
    ``str(error)`` is English (for the model and the logs); ``error.render(lang)`` is for
    the dialogs.
    """

    def __init__(
        self,
        message: str,
        *,
        uncertain: bool = False,
        details: dict | None = None,
        **params: Any,
    ):
        self.template = message
        self.params = params
        super().__init__(render(message, EN, params))
        self.uncertain = uncertain
        self.details = details or {}

    def render(self, locale: Any = EN) -> str:
        return render(self.template, locale, self.params)

    def result(self) -> dict[str, Any]:
        return {"error": str(self), "outcome_may_be_unknown": self.uncertain, **self.details}


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Keep credentials and signed URLs out of any output, including error bodies."""
    if isinstance(value, dict):
        return {
            key: "<redacted>" if str(key).lower() in SECRET_KEYS else redact(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        value = re.sub(r"(?i)\bBasic\s+[A-Za-z0-9+/=]+", "Basic <redacted>", value)
        value = re.sub(r"https?://[^\s\"<>]*\?[^\s\"<>]*", "<redacted-url>", value)
        for secret in sorted((s for s in secrets if s), key=len, reverse=True):
            value = value.replace(secret, "<redacted>")
    return value
