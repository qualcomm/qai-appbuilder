# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Environment for spawning ``uv``: trust the OS certificate store.

Needed behind a TLS-inspecting proxy. It is set through the environment and not
on the command line because the flag changed name: uv 0.14 rejects
``--native-tls`` and older uv does not know ``--system-certs``. An unknown
environment variable is ignored by either.
"""

from __future__ import annotations

import os

__all__ = ["uv_env"]


def uv_env() -> dict[str, str]:
    """A copy of the current environment with the system-certificate switches on."""
    return {**os.environ, "UV_SYSTEM_CERTS": "1", "UV_NATIVE_TLS": "1"}
