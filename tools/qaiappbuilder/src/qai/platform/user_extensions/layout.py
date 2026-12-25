# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Where everything about extensions lives under the app's ``data/`` directory.

::

    <data>/extension/
        installed/<name>/     extensions the user installed
        data/<name>/          what an extension stores
        drafts/<name>/        Extension Studio drafts
        config/<name>.json    non-secret settings
        state.json            enabled / sandbox choices
"""

from __future__ import annotations

from typing import Final

__all__ = ["CONFIG_DIRNAME", "DATA_DIRNAME", "INSTALLED_DIRNAME", "STATE_PATH"]

_ROOT: Final[str] = "extension"

# Path parts, relative to the data root: ``data_root.joinpath(*X)``.
INSTALLED_DIRNAME: Final[tuple[str, str]] = (_ROOT, "installed")
DATA_DIRNAME: Final[tuple[str, str]] = (_ROOT, "data")
CONFIG_DIRNAME: Final[tuple[str, str]] = (_ROOT, "config")
STATE_PATH: Final[tuple[str, str]] = (_ROOT, "state.json")
