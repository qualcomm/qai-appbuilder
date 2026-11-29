# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Logging that can be told apart in the app's shared log file.

The app writes every extension's records to ``<data dir>/logs/backend.log`` but
renders neither the logger name nor the extension name, so a bare message cannot
be traced back to its extension. Every message here therefore starts with
``[qualcomm-package-manager]``: filter the log for that tag.

Never pass an API key, a proxy URL (it may embed credentials), a request header
or a pre-signed download URL (it is a temporary credential) to these functions.
"""

from __future__ import annotations

import logging
from typing import Any

#: The extension's manifest name; also the filter tag in the shared log file.
TAG = "qualcomm-package-manager"

_logger: logging.Logger = logging.getLogger(f"qai.user_extension.{TAG}")


def use(logger: logging.Logger) -> None:
    """Route records through the host-provided ``ctx.logger``."""
    global _logger  # noqa: PLW0603 - one logger per loaded extension
    _logger = logger


def _fmt(message: str) -> str:
    return f"[{TAG}] {message}"


def debug(message: str, *args: Any) -> None:
    _logger.debug(_fmt(message), *args)


def info(message: str, *args: Any) -> None:
    _logger.info(_fmt(message), *args)


def warning(message: str, *args: Any) -> None:
    _logger.warning(_fmt(message), *args)


def error(message: str, *args: Any, exc_info: bool = False) -> None:
    _logger.error(_fmt(message), *args, exc_info=exc_info)
