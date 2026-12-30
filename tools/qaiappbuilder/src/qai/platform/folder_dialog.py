# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The working directory: the system folder dialog, and the check before saving one.

The dialog opens on the computer that runs the backend (Windows only), so callers
must offer it to local requests alone.
"""

from __future__ import annotations

import ctypes
import sys
import tempfile
import threading
import uuid
from ctypes import wintypes
from os import scandir
from pathlib import Path

__all__ = [
    "FolderDialogBusyError",
    "FolderDialogError",
    "clean_folder_path",
    "dialog_supported",
    "folder_problem",
    "pick_folder",
]

_CANCELLED = 0x800704C7  # HRESULT of ERROR_CANCELLED

_lock = threading.Lock()


class FolderDialogError(Exception):
    """The system folder dialog could not be shown."""


class FolderDialogBusyError(FolderDialogError):
    """A folder dialog is already open."""


def dialog_supported() -> bool:
    return sys.platform == "win32"


def clean_folder_path(value: str) -> str:
    """Trim spaces and the quotes Explorer's "Copy as path" puts around a path."""
    text = value.strip()
    if len(text) > 1 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    return text


def folder_problem(value: str) -> str | None:
    """Why ``value`` cannot be a working directory, or ``None`` if it can.

    Read and write access are tried for real: ``os.access`` ignores Windows ACLs.
    """
    path = Path(value)
    try:
        if not path.is_absolute():
            return "not_absolute"
        if not path.exists():
            return "not_found"
        if not path.is_dir():
            return "not_directory"
        with scandir(path):
            pass
        with tempfile.TemporaryFile(dir=path):
            pass
    except (OSError, ValueError):
        return "no_access"
    return None


def _foreground_window() -> int | None:
    # The user has just clicked in the app, so it is the foreground window; owning the
    # dialog to it keeps a background process's window from opening behind the app.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    return user32.GetForegroundWindow()


def _guid(value: str) -> ctypes.Array[ctypes.c_char]:
    return ctypes.create_string_buffer(uuid.UUID(value).bytes_le, 16)


def _call(obj: ctypes.c_void_p, index: int, *args: tuple[type, object]) -> int:
    """Call the method at ``index`` of a COM object's table; returns its HRESULT."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *(kind for kind, _ in args))
    return prototype(table[index])(obj, *(value for _, value in args))


def _check(result: int) -> None:
    if result < 0:
        code = result & 0xFFFFFFFF
        raise FolderDialogError(f"The folder dialog failed (0x{code:X}).")


def pick_folder(initial_dir: str = "") -> str:
    """The chosen folder, or "" if the user cancelled. Blocks until closed."""
    if not dialog_supported():
        raise FolderDialogError("No folder dialog on this system.")
    if not _lock.acquire(blocking=False):
        raise FolderDialogBusyError("A folder dialog is already open.")
    try:
        ole32 = ctypes.OleDLL("ole32")
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None
        shell32 = ctypes.WinDLL("shell32")
        ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED, on this worker thread
        dialog, folder, item = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            ole32.CoCreateInstance(
                _guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7"),  # FileOpenDialog
                None,
                1,  # CLSCTX_INPROC_SERVER
                _guid("d57c7288-d4ad-4768-be02-9d969532d960"),  # IFileOpenDialog
                ctypes.byref(dialog),
            )
            # SetOptions: pick folders, file system only, keep the working directory
            _check(_call(dialog, 9, (wintypes.DWORD, 0x20 | 0x40 | 0x08)))
            shell_item = _guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")  # IShellItem
            if initial_dir and not shell32.SHCreateItemFromParsingName(
                ctypes.c_wchar_p(initial_dir), None, shell_item, ctypes.byref(folder)
            ):
                _check(_call(dialog, 12, (ctypes.c_void_p, folder)))  # SetFolder
            shown = _call(dialog, 3, (wintypes.HWND, _foreground_window()))  # Show
            if shown & 0xFFFFFFFF == _CANCELLED:
                return ""
            _check(shown)
            _check(_call(dialog, 20, (ctypes.c_void_p, ctypes.byref(item))))  # GetResult
            name = ctypes.c_void_p()
            sigdn_filesyspath = (wintypes.DWORD, 0x80058000)
            _check(_call(item, 5, sigdn_filesyspath, (ctypes.c_void_p, ctypes.byref(name))))
            try:
                return ctypes.wstring_at(name)
            finally:
                ole32.CoTaskMemFree(name)
        finally:
            for obj in (item, folder, dialog):
                if obj:
                    _call(obj, 2)  # Release
            ole32.CoUninitialize()
    finally:
        _lock.release()
