# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Unpack a downloaded MCP package (any nesting of zip / tar) and say what is inside.

Why this exists: vendor packages arrive as a zip that holds another zip that holds a
``.whl`` and a folder of ``SKILL.md`` documents. An agent used to unpack them by hand
with a dozen ``exec`` calls, and sometimes stopped at the first ``SKILL.md`` it saw
("this is a skill package") without ever finding the wheel next to it. This module does
the mechanical part once, safely, and returns a plain list of what it found so the
agent can pick the right install action.

It only reads and unpacks. It installs nothing, registers nothing and runs nothing.

Safety: archive members that would land outside the destination (``..``, absolute
paths), links, and archives that are too big / too many / nested too deeply are refused
or skipped and reported, never followed.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from qai.chat.adapters.mcp_wheel_installer import read_wheel_info

__all__ = ["PackageReport", "inspect_package"]

MAX_DEPTH = 4                      # archives inside archives
MAX_FILES = 20_000                 # members per archive
MAX_BYTES = 4 * 1024 ** 3          # total unpacked bytes for one inspection
_LIST_LIMIT = 8                    # how many paths of one kind to print

_TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
_README_RE = re.compile(r"^(readme|quickstart|quick_start|install|getting[-_ ]started)", re.I)


@dataclass(slots=True)
class PackageReport:
    ok: bool
    error: str = ""
    root: str = ""
    unpacked: list[str] = field(default_factory=list)       # archives that were unpacked
    wheels: list[tuple[str, str, str, tuple[str, ...]]] = field(default_factory=list)  # path, dist, version, scripts
    programs: list[str] = field(default_factory=list)       # .exe files
    manifests: list[str] = field(default_factory=list)
    readmes: list[str] = field(default_factory=list)
    skill_md: list[str] = field(default_factory=list)       # SKILL.md files
    pdfs: int = 0
    databases: list[str] = field(default_factory=list)      # .sqlite3 / .db
    warnings: list[str] = field(default_factory=list)


def _is_tar(name: str) -> bool:
    return name.lower().endswith(_TAR_SUFFIXES)


def _is_archive(path: Path) -> bool:
    n = path.name.lower()
    # a wheel IS a zip but it is an installable thing, not a container to open
    return (n.endswith(".zip") and not n.endswith(".whl")) or _is_tar(n)


def _strip_archive_suffix(name: str) -> str:
    low = name.lower()
    for suf in sorted((".zip", *_TAR_SUFFIXES), key=len, reverse=True):
        if low.endswith(suf):
            return name[: -len(suf)]
    return name


def _safe_target(dest: Path, member: str) -> Path | None:
    """Where ``member`` would land, or None when it escapes ``dest`` (zip-slip) or is absolute."""
    if not member or member.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", member):
        return None
    target = (dest / member).resolve()
    try:
        target.relative_to(dest.resolve())
    except ValueError:
        return None
    return target


class _Budget:
    __slots__ = ("bytes",)

    def __init__(self) -> None:
        self.bytes = 0


def _extract_zip(src: Path, dest: Path, budget: _Budget, warnings: list[str]) -> None:
    with zipfile.ZipFile(src) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES:
            raise ValueError(f"{src.name} holds {len(infos)} entries (limit {MAX_FILES})")
        for info in infos:
            target = _safe_target(dest, info.filename)
            if target is None:
                warnings.append(f"skipped unsafe path in {src.name}: {info.filename!r}")
                continue
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:   # symlink
                warnings.append(f"skipped link in {src.name}: {info.filename!r}")
                continue
            budget.bytes += info.file_size
            if budget.bytes > MAX_BYTES:
                raise ValueError(f"unpacked size exceeds {MAX_BYTES // 1024 ** 3} GB")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as fin, open(target, "wb") as fout:
                shutil.copyfileobj(fin, fout)


def _extract_tar(src: Path, dest: Path, budget: _Budget, warnings: list[str]) -> None:
    with tarfile.open(src) as tf:
        members = tf.getmembers()
        if len(members) > MAX_FILES:
            raise ValueError(f"{src.name} holds {len(members)} entries (limit {MAX_FILES})")
        for m in members:
            target = _safe_target(dest, m.name)
            if target is None:
                warnings.append(f"skipped unsafe path in {src.name}: {m.name!r}")
                continue
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not m.isfile():   # links, devices, fifos
                warnings.append(f"skipped non-file entry in {src.name}: {m.name!r}")
                continue
            budget.bytes += m.size
            if budget.bytes > MAX_BYTES:
                raise ValueError(f"unpacked size exceeds {MAX_BYTES // 1024 ** 3} GB")
            target.parent.mkdir(parents=True, exist_ok=True)
            fin = tf.extractfile(m)
            if fin is None:
                continue
            with fin, open(target, "wb") as fout:
                shutil.copyfileobj(fin, fout)


def _unpack_all(root: Path, budget: _Budget, rep: PackageReport) -> None:
    """Open every archive under ``root``, repeatedly, so nested archives are opened too."""
    done: set[Path] = set()
    for _depth in range(MAX_DEPTH):
        found = [
            p for p in sorted(root.rglob("*"))
            if p.is_file() and _is_archive(p) and p not in done
        ]
        if not found:
            return
        for arc in found:
            done.add(arc)
            out = arc.with_name(_strip_archive_suffix(arc.name))
            if out.exists() and out.is_file():
                out = arc.with_name(_strip_archive_suffix(arc.name) + "_unpacked")
            out.mkdir(parents=True, exist_ok=True)
            try:
                (_extract_tar if _is_tar(arc.name) else _extract_zip)(arc, out, budget, rep.warnings)
                rep.unpacked.append(str(arc))
            except (zipfile.BadZipFile, tarfile.TarError, OSError, ValueError, EOFError) as exc:
                rep.warnings.append(f"could not unpack {arc.name}: {type(exc).__name__}: {exc}")
    left = [p for p in root.rglob("*") if p.is_file() and _is_archive(p) and p not in done]
    if left:
        rep.warnings.append(
            f"stopped after {MAX_DEPTH} levels of nested archives; not opened: "
            + ", ".join(p.name for p in left[:5])
        )


def _scan(root: Path, rep: PackageReport) -> None:
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        low = p.name.lower()
        sp = str(p)
        if low.endswith(".whl"):
            try:
                wi = read_wheel_info(p)
                rep.wheels.append((sp, wi.dist_name, wi.version, wi.console_scripts))
            except ValueError as exc:
                rep.warnings.append(f"unreadable wheel {p.name}: {exc}")
        elif low.endswith(".exe"):
            rep.programs.append(sp)
        elif low == "manifest.json":
            rep.manifests.append(sp)
        elif low == "skill.md":
            rep.skill_md.append(sp)
        elif low.endswith(".pdf"):
            rep.pdfs += 1
        elif low.endswith((".sqlite3", ".sqlite", ".db")):
            rep.databases.append(sp)
        elif _README_RE.match(low) and low.endswith((".md", ".txt", ".rst")):
            rep.readmes.append(sp)


def inspect_package(source: str | Path, dest: str | Path | None = None) -> PackageReport:
    """Unpack ``source`` (archive, folder, ``.whl`` or ``.exe``) under ``dest`` and report its contents. Never raises."""
    src = Path(str(source)).expanduser()
    if not src.exists():
        return PackageReport(ok=False, error=f"{src} does not exist")
    rep = PackageReport(ok=True)
    try:
        if src.is_dir():
            root = src
        elif _is_archive(src):
            root = Path(str(dest)).expanduser() if dest else src.parent / (_strip_archive_suffix(src.name) + "_unpacked")
            root.mkdir(parents=True, exist_ok=True)
            budget = _Budget()
            try:
                (_extract_tar if _is_tar(src.name) else _extract_zip)(src, root, budget, rep.warnings)
            except (zipfile.BadZipFile, tarfile.TarError, OSError, ValueError, EOFError) as exc:
                return PackageReport(ok=False, error=f"could not unpack {src.name}: {type(exc).__name__}: {exc}")
            rep.unpacked.append(str(src))
            _unpack_all(root, budget, rep)
        else:
            root = src.parent
            rep.root = str(src)
            _scan_single(src, rep)
            return rep
        rep.root = str(root)
        _scan(root, rep)
    except Exception as exc:  # noqa: BLE001 -- contract: never raise
        return PackageReport(ok=False, error=f"{type(exc).__name__}: {exc}")
    return rep


def _scan_single(path: Path, rep: PackageReport) -> None:
    tmp = path.parent
    low = path.name.lower()
    if low.endswith(".whl"):
        try:
            wi = read_wheel_info(path)
            rep.wheels.append((str(path), wi.dist_name, wi.version, wi.console_scripts))
        except ValueError as exc:
            rep.warnings.append(f"unreadable wheel {path.name}: {exc}")
    elif low.endswith(".exe"):
        rep.programs.append(str(path))
    else:
        rep.warnings.append(f"{path.name}: not an archive, wheel or program; nothing to inspect (folder: {tmp})")


def _shallow_first(paths: list[str]) -> list[str]:
    """The package's own top-level files before anything buried inside a skill folder."""
    return sorted(paths, key=lambda p: (p.replace("\\", "/").count("/"), p))


def _short(paths: list[str], root: str) -> str:
    paths = _shallow_first(paths)
    def rel(p: str) -> str:
        try:
            return os.path.relpath(p, root).replace("\\", "/")
        except ValueError:
            return p
    shown = [rel(p) for p in paths[:_LIST_LIMIT]]
    more = f" (+{len(paths) - _LIST_LIMIT} more)" if len(paths) > _LIST_LIMIT else ""
    return "; ".join(shown) + more


def format_report(rep: PackageReport) -> str:
    """The text the agent reads. Absolute paths are given for what can be installed, so it can be passed on as is."""
    if not rep.ok:
        return f"[mcp_manage] inspect_package FAILED: {rep.error}"
    out = [f"Unpacked/inspected under: {rep.root}"]
    if rep.unpacked:
        out.append(f"Opened {len(rep.unpacked)} archive(s) (nested ones included).")
    if rep.wheels:
        out.append("MCP server wheel(s) -- install with action=\"install_wheel\":")
        for path, dist, ver, scripts in rep.wheels:
            out.append(f"  - {path}  [{dist} {ver}; console scripts: {', '.join(scripts) or 'none'}]")
    if rep.programs:
        out.append("Program(s) (.exe) -- register with action=\"add\" (pick the one for this CPU, see system_info):")
        out.extend(f"  - {p}" for p in rep.programs[:_LIST_LIMIT])
        if len(rep.programs) > _LIST_LIMIT:
            out.append(f"  ... (+{len(rep.programs) - _LIST_LIMIT} more)")
    if rep.manifests:
        out.append("manifest.json: " + _short(rep.manifests, rep.root))
    if rep.databases:
        out.append("Data files (databases): " + _short(rep.databases, rep.root))
    if rep.readmes:
        out.append("README / QUICKSTART (read these for the launch command): " + _short(rep.readmes, rep.root))
    if rep.skill_md:
        out.append(
            f"SKILL.md documents: {len(rep.skill_md)} (e.g. {_short(rep.skill_md, rep.root).split('; ')[0]}). They are documentation "
            "for the model, NOT an MCP server: mcp_manage does not install them."
        )
    if rep.pdfs:
        out.append(f"PDF files: {rep.pdfs} (do not install tools to read them; rely on the README / SKILL.md files).")
    if rep.wheels or rep.programs:
        out.append(
            "Verdict: this package CONTAINS an MCP server"
            + (" (wheel)" if rep.wheels else "")
            + (" and a program" if rep.wheels and rep.programs else (" (program)" if rep.programs else ""))
            + ". Install it, even though it also holds SKILL.md documents. Confirm path + name with the user once."
        )
    else:
        out.append(
            "Verdict: NO .whl and NO .exe found, so there is no MCP server to install in this package."
            + (" It only holds skill documents; offer to import them with the install-skill skill." if rep.skill_md else "")
        )
    out.extend(f"warning: {w}" for w in rep.warnings[:10])
    return "\n".join(out)
