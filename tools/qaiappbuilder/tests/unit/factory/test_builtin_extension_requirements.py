# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Built-in extensions must work right after setup.

Everything a built-in extension lists under ``requires.python`` has to be part of
the application's own dependencies, otherwise it shows as "Failed" until the user
clicks "Install dependencies".
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO = Path(__file__).resolve().parents[3]


def test_builtin_extension_requirements_are_app_dependencies():
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    app = {}
    for text in project["dependencies"]:
        requirement = Requirement(text)
        app.setdefault(canonicalize_name(requirement.name), []).append(requirement)

    manifests = sorted((REPO / "factory" / "extensions").glob("*/extension.json"))
    assert manifests
    missing = []
    for manifest in manifests:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for text in data.get("requires", {}).get("python", []):
            wanted = Requirement(text)
            declared = app.get(canonicalize_name(wanted.name), [])
            # an extension that states a version range must get exactly that range from the app
            if not declared or (
                str(wanted.specifier) and all(d.specifier != wanted.specifier for d in declared)
            ):
                missing.append(f"{manifest.parent.name}: {text}")
    assert not missing, f"add to [project].dependencies in pyproject.toml: {missing}"
