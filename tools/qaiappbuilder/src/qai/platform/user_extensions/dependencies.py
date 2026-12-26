# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Install the ``requires.python`` packages an extension declared (user-triggered).

Only plain PEP 508 ``name[extras] specifier`` requirements are passed on: no URLs,
paths or options. The interpreter is the one running the app.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Sequence

from packaging.requirements import InvalidRequirement, Requirement

from qai.platform.uv_env import uv_env

__all__ = ["DependencyError", "install_requirements"]

_TIMEOUT_S = 600
_TAIL = 1500


class DependencyError(Exception):
    """The requirements were not installed; the message is shown to the user."""


def install_requirements(requirements: Sequence[str]) -> None:
    """``uv pip install`` (or ``pip install``) into this interpreter. Blocking."""
    specs: list[str] = []
    for text in requirements:
        try:
            requirement = Requirement(text)
        except InvalidRequirement as exc:
            raise DependencyError(f"invalid requirement {text!r}: {exc}") from None
        if requirement.url:
            raise DependencyError(f"{text!r}: URL requirements are not installed")
        specs.append(str(requirement))
    if not specs:
        return
    uv = shutil.which("uv")
    command = (
        [uv, "pip", "install", "--python", sys.executable, *specs]
        if uv
        else [sys.executable, "-m", "pip", "install", "--prefer-binary", *specs]
    )
    try:
        done = subprocess.run(  # noqa: S603 - fixed program, validated requirement strings
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT_S,
            check=False,
            env=uv_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DependencyError(f"{type(exc).__name__}: {exc}") from None
    if done.returncode:
        raise DependencyError((done.stderr or done.stdout)[-_TAIL:].strip())
