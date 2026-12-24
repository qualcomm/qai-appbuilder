# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Check (and pack) an extension that must run on appbuilder AND ModelBuilder.

Usage, from the qaiappbuilder directory, with appbuilder's Python::

    python docs/extension-compat/check_extension.py <path>/<name> [--zip <out_dir>]

It runs appbuilder's own manifest parser and package checks, the extra import
rules of ModelBuilder, and (when ``node`` is installed) calls ``activate(api)``
with an api that has only the members both hosts provide. It does not replace
installing the package in both applications.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from qai.platform.user_extensions.manifest import load_manifest  # noqa: E402
from qai.platform.user_extensions.package_check import check_package  # noqa: E402
from qai.platform.user_extensions.portability import (  # noqa: E402
    portability_errors,
    portability_warnings,
)

_SKIP_DIRS = {"__pycache__", ".git", "node_modules"}

_NODE = r"""
const { pathToFileURL } = require("url");
const noop = () => undefined;
const vue = {};
for (const k of ["h","ref","shallowRef","reactive","computed","watch","watchEffect",
  "onMounted","onUnmounted","nextTick","defineComponent"]) vue[k] = (x) => x;
vue.Fragment = {}; vue.Teleport = {};
const api = {
  name: process.argv[2], vue,
  i18n: { locale: { value: "en" }, t: (k) => k, merge: noop },
  http: { json: noop, upload: noop, postForm: noop },
  composer: { fillPrompt: noop, submit: noop },
  overlays: { register: noop, open: noop },
  composerActions: { register: noop }, settingsSections: { register: noop },
  components: { useToast: noop },
  modes: { register: (s) => s.id, has: () => true },
};
import(pathToFileURL(process.argv[1]).href)
  .then((m) => {
    const out = m.activate(api);
    if (out && typeof out.then === "function") throw new Error("activate() must be synchronous");
  })
  .catch((e) => { console.error(e.message); process.exit(1); });
"""


def package_files(root: Path) -> list[Path]:
    return sorted(
        p for p in root.rglob("*")
        if p.is_file() and not _SKIP_DIRS & set(p.relative_to(root).parts) and p.suffix != ".pyc"
    )


def check(root: Path) -> list[str]:
    try:
        manifest = load_manifest(root)
        check_package(manifest)
    except Exception as exc:  # noqa: BLE001 - report whatever the host would report
        return [str(exc)]
    errors = [*portability_errors(manifest), *portability_warnings(manifest)]
    if not (manifest.ui or manifest.frontend):
        errors.append("no x_appbuilder.ui and no frontend: no entry in appbuilder's menu")

    node = shutil.which("node")
    if manifest.frontend and node:
        result = subprocess.run(
            [node, "-e", _NODE, str(root / manifest.frontend), manifest.name],
            capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        )
        if result.returncode:
            errors.append(f"activate() failed with the shared api: {result.stderr.strip()}")
    elif manifest.frontend:
        print("note: node not found, activate() was not run")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--zip", type=Path, metavar="OUT_DIR", help="pack when the check passes")
    args = parser.parse_args()
    root = args.directory.resolve()
    errors = check(root)
    if errors:
        print("FAILED")
        for error in errors:
            print(" -", error)
        return 1
    print("OK")
    if args.zip:
        manifest = load_manifest(root)
        out = args.zip / f"{manifest.name}-{manifest.version}.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in package_files(root):
                archive.write(path, f"{manifest.name}/{path.relative_to(root).as_posix()}")
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
