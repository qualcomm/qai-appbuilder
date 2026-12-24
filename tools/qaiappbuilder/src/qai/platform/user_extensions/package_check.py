# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Package admission checks shared by install and load (MB rules).

* :func:`check_python_package` -- ``python/<python_package>/__init__.py`` exists,
  resolves inside the extension, and ``python/`` holds no other importable
  top-level name (``python/`` goes on ``sys.path``; a stray module would shadow
  the standard library for the whole process). Same rule as MB
  ``catalog._import_package``.
* :func:`check_frontend_graph` -- the front end is native ESM rooted at
  ``frontend/index.js``; every import is a relative literal that stays inside
  ``frontend/`` and names an existing ``.js`` / ``.mjs`` file; ``eval`` /
  ``Function`` / ``Worker`` etc. are refused. A port of MB
  ``qai.platform.extensions.frontend_graph`` (a conservative lexical
  recognizer, never executes JavaScript): what passes here passes on MB.

Stdlib only. Both raise :class:`PackageError` with a user-facing reason.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .manifest import FRONTEND_ENTRY, ExtensionManifest

__all__ = [
    "PYTHON_DIRNAME",
    "PackageError",
    "check_frontend_graph",
    "check_package",
    "check_python_package",
    "module_imports",
]

PYTHON_DIRNAME: Final[str] = "python"
_IMPORTABLE_SUFFIXES: Final[frozenset[str]] = frozenset({".py", ".pyw", ".pyc", ".pyd", ".so"})
_FRONTEND_DIR: Final[str] = "frontend"
_ASCII_MAX: Final[int] = 127
_DYNAMIC_CODE_WORDS: Final[frozenset[str]] = frozenset(
    {"eval", "Function", "AsyncFunction", "importScripts", "Worker", "SharedWorker"}
)
_DYNAMIC_IMPORT_TOKENS: Final[int] = 3  # ``(`` + string literal + ``)``
_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


class PackageError(ValueError):
    """The extension's files break an admission rule (the message says which)."""


def check_package(manifest: ExtensionManifest) -> None:
    """Every admission check that applies to ``manifest``."""
    if manifest.python_package is not None:
        check_python_package(manifest.root, manifest.python_package)
    if manifest.frontend is not None:
        check_frontend_graph(manifest.root)


# -- python ------------------------------------------------------------------------


def check_python_package(root: Path, package: str) -> Path:
    """Validate ``<root>/python/<package>``; return the resolved ``python/`` directory."""
    python_dir = root / PYTHON_DIRNAME
    init_file = python_dir / package / "__init__.py"
    if not init_file.is_file():
        raise PackageError(f"python_package {package!r} has no python/{package}/__init__.py")
    try:
        resolved_root = root.resolve(strict=True)
        for confined in (python_dir, python_dir / package):
            if not confined.resolve(strict=True).is_relative_to(resolved_root):
                raise PackageError(f"python/{confined.name} resolves outside the extension")
        stray = [
            entry.name
            for entry in sorted(python_dir.iterdir())
            if entry.name != package
            and not entry.name.startswith((".", "__"))
            and (entry.is_dir() or entry.suffix.lower() in _IMPORTABLE_SUFFIXES)
        ]
        resolved = python_dir.resolve(strict=True)
    except OSError as exc:
        raise PackageError(f"cannot read python/: {exc}") from exc
    if stray:
        raise PackageError(
            f"python/ may only contain the package {package!r}; also importable: "
            + ", ".join(repr(n) for n in stray)
        )
    return resolved


# -- frontend (port of MB frontend_graph.py) -------------------------------------------


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    text: str


def _skip_comment(source: str, i: int) -> int | None:
    if source.startswith("//", i):
        end = source.find("\n", i + 2)
        return len(source) if end < 0 else end + 1
    if source.startswith("/*", i):
        end = source.find("*/", i + 2)
        if end < 0:
            raise ValueError("unterminated comment")
        return end + 2
    return None


def _read_string(source: str, i: int) -> tuple[_Token, int]:
    quote = source[i]
    start = i + 1
    i += 1
    escaped = False
    while i < len(source) and source[i] != quote:
        if source[i] == "\\":
            escaped = True
            i += 2
        else:
            if quote == "`" and source.startswith("${", i):
                raise ValueError("interpolated template literal cannot be statically admitted")
            i += 1
    if i >= len(source):
        raise ValueError("unterminated string")
    return _Token("escaped" if escaped else "string", source[start:i]), i + 1


def _tokens(source: str) -> list[_Token]:
    out: list[_Token] = []
    i = 0
    while i < len(source):
        c = source[i]
        if c.isspace():
            i += 1
            continue
        after = _skip_comment(source, i)
        if after is not None:
            i = after
            continue
        if c in "'\"`":
            token, i = _read_string(source, i)
            out.append(token)
            continue
        if c in "/\\" or (ord(c) > _ASCII_MAX and not c.isspace()):
            raise ValueError(
                "regex literal / division / escaped or non-ASCII identifier (MB refuses it; "
                "use RegExp-free code, multiply by a reciprocal, or move text into strings)"
            )
        match = _WORD_RE.match(source, i)
        if match:
            word = match.group()
            if word in _DYNAMIC_CODE_WORDS:
                raise ValueError(f"{word!r} (dynamic code) is not allowed")
            out.append(_Token("word", word))
            i = match.end()
        else:
            out.append(_Token("punct", c))
            i += 1
    return out


def _import_specifier(rest: list[_Token]) -> str | None:
    if rest and rest[0].text == ".":
        return None  # import.meta
    if rest and rest[0].text == "(":
        if len(rest) < _DYNAMIC_IMPORT_TOKENS or rest[1].kind != "string" or rest[2].text != ")":
            raise ValueError("a dynamic import must have one plain string literal argument")
        return rest[1].text
    if rest and rest[0].kind == "string":
        return rest[0].text
    terminator = next((j for j, t in enumerate(rest) if t.text in {";", "="}), len(rest))
    clause = rest[:terminator]
    from_index = next(
        (j for j, t in enumerate(clause) if t.kind == "word" and t.text == "from"), None
    )
    if (
        from_index is None
        or from_index + 1 >= len(clause)
        or clause[from_index + 1].kind != "string"
    ):
        raise ValueError("import declaration is not statically provable")
    return clause[from_index + 1].text


def _reexport_specifier(rest: list[_Token]) -> str | None:
    if not rest or rest[0].text not in {"*", "{"}:
        return None
    end = next((j for j, t in enumerate(rest) if t.text == ";"), len(rest))
    clause = rest[:end]
    for j, t in enumerate(clause):
        if t.kind == "word" and t.text == "from":
            if j + 1 >= len(clause) or clause[j + 1].kind != "string":
                raise ValueError("re-export path is not statically provable")
            return clause[j + 1].text
    return None


def module_imports(source: str) -> tuple[str, ...]:
    """Every import / re-export specifier of one ES module (``ValueError`` if unprovable)."""
    tokens = _tokens(source)
    imports: list[str] = []
    for i, token in enumerate(tokens):
        if token.kind != "word" or token.text not in {"import", "export"}:
            continue
        if i and tokens[i - 1].text == ".":
            continue  # a property named import / export
        rest = tokens[i + 1 :]
        spec = _import_specifier(rest) if token.text == "import" else _reexport_specifier(rest)
        if spec is not None:
            imports.append(spec)
    return tuple(imports)


def check_frontend_graph(root: Path) -> None:
    """Admit ``<root>/frontend`` as MB would (see the module docstring)."""
    frontend = root / _FRONTEND_DIR
    if not (root / FRONTEND_ENTRY).is_file():
        raise PackageError(f"frontend entry {FRONTEND_ENTRY} is missing")
    try:
        base = frontend.resolve(strict=True)
        if not base.is_relative_to(root.resolve(strict=True)):
            raise PackageError("frontend/ resolves outside the extension")
        files: dict[str, Path] = {}
        for path in sorted(frontend.rglob("*")):
            if path.is_symlink():
                raise PackageError(f"frontend/{path.relative_to(frontend).as_posix()} is a link")
            if path.is_file():
                files[f"{_FRONTEND_DIR}/{path.relative_to(frontend).as_posix()}"] = path
    except OSError as exc:
        raise PackageError(f"cannot read frontend/: {exc}") from exc
    for rel, path in files.items():
        if not rel.endswith((".js", ".mjs")):
            continue
        try:
            source = path.read_bytes().decode("utf-8", errors="strict")
            specifiers = module_imports(source)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise PackageError(f"{rel}: {exc}") from None
        for spec in specifiers:
            if not spec.startswith(("./", "../")) or any(c in spec for c in "\\%?#:"):
                raise PackageError(
                    f"{rel}: import {spec!r} is not allowed (only relative imports inside "
                    "frontend/; use api.vue instead of importing 'vue')"
                )
            target = posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
            if (
                not target.startswith(_FRONTEND_DIR + "/")
                or target not in files
                or not target.endswith((".js", ".mjs"))
            ):
                raise PackageError(f"{rel}: import {spec!r} escapes frontend/ or is missing")
