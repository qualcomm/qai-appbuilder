# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Thin wrappers over the host-provided ``ctx.logger``.

The host prefixes every message with ``[qualcomm-case-manager] ``. Never pass a
password, an Authorization header, a proxy URL, a request/response body or a
pre-signed upload URL to these functions.
"""

from __future__ import annotations

import logging
from typing import Any

TAG = "qualcomm-case-manager"

_logger: logging.Logger = logging.getLogger(f"qai.user_extension.{TAG}")


def use(logger: logging.Logger) -> None:
    global _logger  # noqa: PLW0603 - one logger per loaded extension
    _logger = logger


def info(message: str, *args: Any) -> None:
    _logger.info(message, *args)


def warning(message: str, *args: Any) -> None:
    _logger.warning(message, *args)


def error(message: str, *args: Any) -> None:
    _logger.error(message, *args)
