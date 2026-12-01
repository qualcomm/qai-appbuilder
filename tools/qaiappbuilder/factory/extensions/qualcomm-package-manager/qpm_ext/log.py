# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Thin wrappers over the host-provided ``ctx.logger``.

The host starts every message of ``ctx.logger`` with ``[qualcomm-package-manager] ``
by itself, so nothing here adds a prefix: filter the shared log file
(``<data dir>/logs/backend.log``) for that tag.

Never pass an API key, a proxy URL (it may embed credentials), a request header
or a pre-signed download URL (it is a temporary credential) to these functions.
"""

from __future__ import annotations

import logging
from typing import Any

#: The extension's manifest name; the host logger is ``qai.user_extension.<name>``.
TAG = "qualcomm-package-manager"

_logger: logging.Logger = logging.getLogger(f"qai.user_extension.{TAG}")


def use(logger: logging.Logger) -> None:
    """Route records through the host-provided ``ctx.logger``."""
    global _logger  # noqa: PLW0603 - one logger per loaded extension
    _logger = logger


def debug(message: str, *args: Any) -> None:
    _logger.debug(message, *args)


def info(message: str, *args: Any) -> None:
    _logger.info(message, *args)


def warning(message: str, *args: Any) -> None:
    _logger.warning(message, *args)


def error(message: str, *args: Any, exc_info: bool = False) -> None:
    _logger.error(message, *args, exc_info=exc_info)
