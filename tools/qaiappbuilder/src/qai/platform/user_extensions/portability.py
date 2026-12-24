# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The package rules ModelBuilder (MB) applies on import, checked here too.

Applied when a user INSTALLS a package (not on every load: appbuilder itself reads
``<extension>/config.toml`` of an installed extension), and by
``docs/extension-compat/check_extension.py``. Stdlib only.

* :func:`portability_errors` -- MB would refuse the package.
* :func:`portability_warnings` -- MB installs it but the user cannot reach it.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from .manifest import ExtensionManifest

__all__ = ["portability_errors", "portability_warnings"]

_MAX_FILES = 200
_SKIPPED_DIRS = {"__pycache__", ".git", "node_modules"}
_RESERVED_DIRS = {"config", "local", "secrets", "credentials"}  # top level only
_RESERVED_FILES = {"config.json", "config.toml", "user-config.json", "secrets.json", ".ds_store"}
_BINARY_SUFFIXES = {".png", ".webp"}
_SOURCE_SUFFIXES = {".ts", ".tsx", ".vue"}
# hook -> (positional parameters, the other parameter names, must be synchronous)
_HOOKS: dict[str, tuple[int, list[str], bool]] = {
    "build_services": (1, [], True),
    "wire_into_chat": (2, [], True),
    "on_startup": (1, ["is_primary"], False),
    "on_shutdown": (1, [], False),
}


def _files(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and not _SKIPPED_DIRS & set(p.relative_to(root).parts)
        and p.suffix != ".pyc"
    )


def _skill_errors(path: Path, rel: str) -> list[str]:
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    head: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, sep, value = line.partition(":")
            if sep:
                head[key.strip()] = value.strip().strip("\"'")
    errors = []
    if head.get("name") != path.parent.name:
        errors.append(f"{rel}: front matter 'name' must equal the directory name")
    if not head.get("description"):
        errors.append(f"{rel}: front matter needs a 'description'")
    return errors


def _hook_errors(init: Path, rel: str) -> list[str]:
    try:
        tree = ast.parse(init.read_text(encoding="utf-8-sig"))
    except (SyntaxError, ValueError) as exc:
        return [f"{rel}: {exc}"]
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    bound: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            functions[node.name] = node
            bound.add(node.name)
        elif isinstance(node, ast.ImportFrom):
            bound.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.Assign):
            bound.update(t.id for t in node.targets if isinstance(t, ast.Name))
    if not bound & _HOOKS.keys():
        return [f"{rel}: define a hook, e.g. wire_into_chat(ctx, services)"]
    errors = []
    for name, (count, extra, sync) in _HOOKS.items():
        fn = functions.get(name)
        if fn is None:
            continue
        args = fn.args
        positional = [*args.posonlyargs, *args.args]
        others = [a.arg for a in positional[count:]] + [a.arg for a in args.kwonlyargs]
        if (
            (sync and isinstance(fn, ast.AsyncFunctionDef))
            or len(positional) < count
            or sorted(others) != extra
            or args.vararg
            or args.kwarg
        ):
            wanted = ", ".join([f"{count} positional", *extra])
            kind = "a plain def" if sync else "def or async def"
            errors.append(f"{rel}: {name} must be {kind} taking {wanted}")
    return errors


def portability_errors(manifest: ExtensionManifest) -> list[str]:
    """Why ModelBuilder would refuse to import this package (empty: it would not)."""
    root = manifest.root
    errors: list[str] = []
    files = _files(root)
    if len(files) > _MAX_FILES:
        errors.append(f"more than {_MAX_FILES} files")
    for path in files:
        relative = path.relative_to(root)
        rel = relative.as_posix()
        top = relative.parts[0].lower() if len(relative.parts) > 1 else ""
        if top in _RESERVED_DIRS or path.name.lower() in _RESERVED_FILES:
            errors.append(f"{rel}: this name is reserved for local state")
        if path.suffix.lower() in _SOURCE_SUFFIXES:
            errors.append(f"{rel}: sources that need compiling are not accepted")
        if path.suffix.lower() in _BINARY_SUFFIXES:
            continue
        data = path.read_bytes()
        try:
            data.decode("utf-8")
            text_ok = not data.startswith(b"\xef\xbb\xbf") and b"\x00" not in data
        except UnicodeDecodeError:
            text_ok = False
        if not text_ok:
            errors.append(f"{rel}: must be UTF-8 text without BOM")
        if path.name == "SKILL.md":
            errors.extend(_skill_errors(path, rel))
    if manifest.python_package:
        rel = f"python/{manifest.python_package}/__init__.py"
        errors.extend(_hook_errors(root / rel, rel))
    return errors


def portability_warnings(manifest: ExtensionManifest) -> list[str]:
    """What installs on ModelBuilder but leaves the user without a way to use it."""
    try:
        raw = json.loads((manifest.root / "extension.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    contributes = raw.get("contributes") or {}
    modes = contributes.get("modes") or []
    if not modes:
        return ["ModelBuilder: no contributes.modes, so it has no entry in the Extension menu"]
    return [
        f"ModelBuilder: tool {tool.get('name')!r} has no advertise_modes "
        "and may not reach the model"
        for tool in contributes.get("tools") or []
        if not tool.get("advertise_modes")
    ]
