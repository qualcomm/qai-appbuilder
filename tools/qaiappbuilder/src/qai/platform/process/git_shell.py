# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

r"""Locate a usable Git-for-Windows ``bash.exe`` / ``sh.exe``.

Single source of truth shared by the ``exec`` tool, the chat-streaming exec
path and ``background_process`` (previously three copies that only looked in
``%LOCALAPPDATA%\QAIModelBuilder\git``).

Windows only: on Linux / macOS this returns ``None`` and callers keep using
the OS's own ``/bin/sh`` (``_select_shell`` runs ``[shell, "-c", cmd]``).

Candidate order (first group that has an existing file wins):

1. ``%LOCALAPPDATA%\QAIModelBuilder\git`` — only present when the user ran
   ``Setup.bat --git``. Kept first so existing installs behave as before.
   Both ``bin\`` and ``usr\bin\`` are candidates and the front-end whose PE
   machine matches the running process is preferred: ``_build_exec_env``
   puts this directory's tool dirs on PATH, so either front-end works.
2. The system Git for Windows: registry ``GitForWindows\InstallPath``
   (HKLM then HKCU), then ``%ProgramFiles%\Git`` / ``%ProgramFiles(x86)%\Git`` /
   ``%LOCALAPPDATA%\Programs\Git``. ONLY ``bin\{sh,bash}.exe`` qualifies, never
   ``usr\bin``: the ``bin\`` wrapper makes bash put ``/usr/bin`` and
   ``/mingw64/bin`` on PATH, whereas ``usr\bin\bash.exe`` starts with the
   inherited PATH and cannot find ``ls`` / ``sed`` / ``git``. We do not touch
   the system Git's PATH, so choosing ``usr\bin`` would break every command.
   Architecture is NOT used to choose between candidates here (there is one).

Shared by ``qai.ai_coding`` (exec tool), ``qai.platform.background_process`` and
the chat context (tool-description hint). ``qai/tools/infrastructure/exec_env.py``
only builds PATH and does not resolve bash, so it does not use this module.

Lives in ``qai.platform`` (the shared kernel) so every bounded context may use
it without breaking the ``context-isolation`` contract.
"""

from __future__ import annotations

import os
import platform
import sys
import threading
import time
from pathlib import Path

__all__ = [
    "GIT_BASH_HINT",
    "apply_exec_hint",
    "clear_cache",
    "exec_tool_hint",
    "current_pe_machine",
    "git_bash_available",
    "pe_machine",
    "resolve_git_shell",
]

#: How long a "not found" answer is reused. A positive answer is re-validated
#: with ``is_file`` on every call instead (cheap), so deleting Git is noticed.
_NEGATIVE_TTL_SECONDS = 30.0

_lock = threading.Lock()
_positive: dict[str, str] = {}
_negative: dict[str, float] = {}


def pe_machine(path: Path) -> int | None:
    """PE ``Machine`` field of a Windows executable, or ``None`` on any failure.

    ``0x8664`` = x86-64, ``0xAA64`` = ARM64, ``0x014C`` = x86-32.
    """
    try:
        with path.open("rb") as fh:
            if fh.read(2) != b"MZ":
                return None
            fh.seek(0x3C)
            e_lfanew = int.from_bytes(fh.read(4), "little")
            fh.seek(e_lfanew)
            if fh.read(4) != b"PE\x00\x00":
                return None
            return int.from_bytes(fh.read(2), "little")
    except OSError:
        return None


def current_pe_machine() -> int | None:
    """PE ``Machine`` value matching the running Python process, or ``None``."""
    machine = platform.machine().upper()
    if machine in ("AMD64", "X86_64", "EM64T"):
        return 0x8664
    if machine in ("ARM64", "AARCH64"):
        return 0xAA64
    if machine in ("X86", "I386", "I686"):
        return 0x014C
    return None


def _registry_install_paths() -> list[Path]:
    """``InstallPath`` values written by the Git for Windows installer."""
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows
        return []
    found: list[Path] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        # Read the 64-bit view so a 32-bit interpreter does not land in
        # WOW6432Node; also try the default view for per-user / 32-bit Git.
        for view in (winreg.KEY_WOW64_64KEY, 0):
            try:
                with winreg.OpenKey(
                    hive,
                    r"SOFTWARE\GitForWindows",
                    0,
                    winreg.KEY_READ | view,
                ) as key:
                    value, _ = winreg.QueryValueEx(key, "InstallPath")
            except OSError:
                continue
            if isinstance(value, str) and value:
                path = Path(value)
                if path not in found:
                    found.append(path)
    return found


def _candidate_groups(shell_name: str) -> list[tuple[list[Path], bool]]:
    """Candidate groups as ``(paths, arch_match)``; see the module docstring."""
    exe = f"{shell_name}.exe"
    groups: list[tuple[list[Path], bool]] = []

    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        root = Path(local) / "QAIModelBuilder" / "git"
        groups.append(([root / "bin" / exe, root / "usr" / "bin" / exe], True))

    system_roots = _registry_install_paths()
    for env_name, sub in (
        ("ProgramFiles", "Git"),
        ("ProgramFiles(x86)", "Git"),
    ):
        base = os.environ.get(env_name, "")
        if base:
            system_roots.append(Path(base) / sub)
    if local:
        system_roots.append(Path(local) / "Programs" / "Git")

    seen: set[str] = set()
    system: list[Path] = []
    for root in system_roots:
        # ``bin\`` only — see the module docstring (PATH is set by that wrapper).
        cand = root / "bin" / exe
        key = str(cand).lower()
        if key not in seen:
            seen.add(key)
            system.append(cand)
    if system:
        groups.append((system, False))
    return groups


def _pick(existing: list[Path]) -> str:
    """Prefer the front-end matching the process arch, else the first one."""
    want = current_pe_machine()
    if want is not None:
        for cand in existing:
            if pe_machine(cand) == want:
                return str(cand)
    return str(existing[0])


def resolve_git_shell(shell_name: str) -> str | None:
    """Absolute path of ``sh.exe`` / ``bash.exe`` on Windows, else ``None``."""
    if sys.platform != "win32" or shell_name not in ("sh", "bash"):
        return None
    now = time.monotonic()
    with _lock:
        cached = _positive.get(shell_name)
        if cached is not None and Path(cached).is_file():
            return cached
        _positive.pop(shell_name, None)
        until = _negative.get(shell_name)
        if until is not None and now < until:
            return None
    chosen: str | None = None
    for group, arch_match in _candidate_groups(shell_name):
        existing = [c for c in group if c.is_file()]
        if existing:
            chosen = _pick(existing) if arch_match else str(existing[0])
            break
    with _lock:
        if chosen is not None:
            _positive[shell_name] = chosen
            _negative.pop(shell_name, None)
        else:
            _negative[shell_name] = now + _NEGATIVE_TTL_SECONDS
    return chosen


def git_bash_available() -> bool:
    """True when a Git bash can be spawned on this machine."""
    return resolve_git_shell("bash") is not None or resolve_git_shell("sh") is not None


#: Appended to the ``exec`` tool description ONLY when a Git bash exists.
#: Wording is "prefer", not "always" (decided 2026-12-11): cmd / PowerShell
#: syntax still needs its own shell.
GIT_BASH_HINT = (
    "GIT BASH IS AVAILABLE on this machine. On Windows prefer shell='sh' "
    "(Git Bash) for POSIX tools (ls, grep, sed, cat ...), `&&` chains, "
    "heredocs and $(...); use shell='powershell' for PowerShell cmdlets / "
    "$env: variables and shell='cmd' for .bat/.cmd files and cmd built-ins. "
    "Git Bash notes: do NOT use process substitution `<(...)` / `>(...)` "
    "(Windows programs such as node/python cannot open its /proc/<pid>/fd "
    "path) — pipe the data or write a temp file instead; paths may be "
    "`C:/dir` or `/c/dir`."
)


def exec_tool_hint() -> str:
    """Text to append to the ``exec`` description, or ``""`` without Git bash."""
    return GIT_BASH_HINT if git_bash_available() else ""


def apply_exec_hint(schemas: list[dict]) -> list[dict]:
    """Return *schemas* with the Git-bash hint appended to ``exec``'s description.

    Shared by every place that advertises tools to a model (main chat turn,
    sub-agent, discussion speaker) so they cannot drift. Returns the input
    object unchanged when no Git bash exists; never mutates the input or the
    shared tool registry. Evaluated per call, so installing Git mid-session
    takes effect without a restart.
    """
    hint = exec_tool_hint()
    if not hint:
        return schemas
    out: list[dict] = []
    for schema in schemas:
        fn = schema.get("function") if isinstance(schema, dict) else None
        if isinstance(fn, dict) and fn.get("name") == "exec":
            desc = fn.get("description") or ""
            out.append({**schema, "function": {**fn, "description": f"{desc}\n\n{hint}"}})
        else:
            out.append(schema)
    return out


def clear_cache() -> None:
    """Forget cached results (tests, or after installing Git)."""
    with _lock:
        _positive.clear()
        _negative.clear()
