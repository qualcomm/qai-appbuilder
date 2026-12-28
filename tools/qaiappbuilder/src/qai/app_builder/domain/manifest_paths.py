# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Manifest ``installPath`` / ``contextBins`` containment (single source of truth).

A Pack manifest names its weight files with paths relative to a weights
anchor (``<install_root>`` for built-in Packs, ``user_weights_root`` for user
imports), e.g. ``models/<id>/encoder.bin``. User-imported manifests are
untrusted input, and those paths drive real filesystem writes (import
staging), deletes (pack cleanup) and loads (sticky worker), so every consumer
goes through :func:`anchor_manifest_path`.

Rules (:func:`manifest_path_error`): reject an empty string, a NUL byte, any
absolute form (POSIX ``/x``, a drive letter ``C:`` / ``C:\\x``, a rooted
``\\x``, UNC ``\\\\server\\share``), any ``..`` segment and any segment that
Win32 would shrink to ``.``/``..``/empty by stripping trailing dots and spaces
(``.. ``, ``...``), a path naming the root itself (``.``), and reserved DOS
device names (``NUL``, ``models/CON``; via ``ntpath.isreserved`` on Python
3.13+). ``/`` and ``\\`` both count as separators; a trailing ``/``
(``models/melotts-zh/``) and a mid-path ``.`` (``models/./x``) stay allowed.
:func:`anchor_manifest_path` then joins the path onto the root and checks the
normalised result is still inside it.

Reserved names follow ``ntpath.isreserved``'s conservative reading: a device
name with an extension (``con.bin``, ``models/aux.txt``) is rejected too.
Windows 11 actually treats such names as ordinary files, but Windows 10 (and
earlier) still opens the device for them, so a manifest using one would
read/write ``CON``/``AUX`` there; no real weight file needs such a name.

Containment is LEXICAL (``abspath`` + ``normpath``), deliberately not
``Path.resolve()``: ``resolve()`` follows junctions and symlinks, so an
install whose ``models/`` (or a per-model dir) is a junction to a large
weights directory on another drive would be misjudged as escaping the root
and every model there would become unusable. That costs no safety: the only
attacker-controlled input is the manifest string, and every way a string can
leave the root (absolute / drive / UNC / ``..``) is already rejected
lexically; links *inside* the root are created by the local user, not by a
manifest.
"""

from __future__ import annotations

import ntpath
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

__all__ = ["anchor_manifest_path", "manifest_path_error"]

_SEPARATORS = re.compile(r"[\\/]")

#: Python >= 3.13 only. Reserved DOS device names (``NUL``, ``models/CON``,
#: ``CONIN$``, ``aux.bin``) open the device, not a file under the root.
_isreserved = getattr(ntpath, "isreserved", None)


def manifest_path_error(raw: str) -> str | None:  # noqa: PLR0911 - one reason per rule
    """Why ``raw`` is not a safe root-relative manifest path, or ``None``."""
    if not isinstance(raw, str) or not raw:
        return "must be a non-empty relative path"
    if "\x00" in raw:
        return "must not contain a NUL byte"
    if (
        PurePosixPath(raw).is_absolute()
        or PureWindowsPath(raw).anchor  # "C:", "C:\\", "\\", "\\\\srv\\share\\"
        or raw.startswith(("/", "\\"))
    ):
        return "must be relative (no absolute, drive-letter or UNC path)"
    segments = _SEPARATORS.split(raw)
    for seg in segments:
        if not seg:
            continue  # "models/m/" (trailing or doubled separator) is harmless
        # Win32 strips trailing dots and spaces from every path component, so
        # ".. " / "..." / ". " reach the filesystem as "..", "." or "" even
        # though ``normpath`` keeps them literal — reject them by that view.
        win = seg.rstrip(". ")
        if seg == ".." or (win in ("", ".") and seg != "."):
            return "must not contain a '..' segment or a segment made only of dots/spaces"
    # A plain "." segment in the middle ("models/./x") is harmless, but a path
    # naming the root itself ("." / "./" / "a/.") is not a file inside it.
    if os.path.normpath(raw.replace("\\", "/")) == ".":
        return "must name a path below the root, not the root itself"
    if _isreserved is not None and _isreserved(raw):
        return "must not use a reserved Windows device name (CON, NUL, COM1, ...)"
    return None


def anchor_manifest_path(raw: str, root: Path) -> Path | None:
    """``root / raw`` when ``raw`` is safe and stays inside ``root``, else ``None``.

    The returned path is lexically normalised (no ``.`` segments, native
    separators); it is NOT symlink-resolved — see the module docstring.
    """
    if manifest_path_error(raw) is not None:
        return None
    base = os.path.normpath(os.path.abspath(root))
    candidate = Path(os.path.normpath(os.path.join(base, raw)))
    if not candidate.is_relative_to(base):
        return None
    return candidate
