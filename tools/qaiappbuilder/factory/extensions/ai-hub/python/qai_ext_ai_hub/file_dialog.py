# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The system file and folder dialogs, so a path is picked instead of being typed.

The backend runs on the user's own computer, so the dialog is visible to the user and
returns the real path: nothing is copied. A browser file input cannot give that path.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes

from .errors import HubError

_PATH_CHARS = 32 * 1024
_FLAGS = (
    0x00080000  # OFN_EXPLORER
    | 0x00001000  # OFN_FILEMUSTEXIST
    | 0x00000800  # OFN_PATHMUSTEXIST
    | 0x00000008  # OFN_NOCHANGEDIR: do not move the backend's working directory
)

_CANCELLED = 0x800704C7  # HRESULT of ERROR_CANCELLED

_lock = threading.Lock()


class _OpenFileName(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", ctypes.c_void_p),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


def file_filter(suffixes: tuple[str, ...]) -> str:
    """The dialog's filter: NUL-separated (label, patterns) pairs."""
    patterns = ";".join(f"*{suffix}" for suffix in suffixes)
    return f"Model files ({patterns})\0{patterns}\0\0"


@contextmanager
def _one_dialog() -> Iterator[None]:
    if sys.platform != "win32":
        raise HubError("dialog_unavailable", "Type the full path: no file dialog here.", 501)
    if not _lock.acquire(blocking=False):
        raise HubError("dialog_busy", "A file dialog is already open.", 409)
    try:
        yield
    finally:
        _lock.release()


def _foreground_window() -> int | None:
    # The user has just clicked in the app, so it is the foreground window; owning the
    # dialog to it keeps a background process's window from opening behind the app.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    return user32.GetForegroundWindow()


def pick_file(suffixes: tuple[str, ...], initial_dir: str = "") -> str:
    """The chosen absolute path, or "" if the user cancelled. Blocks until closed."""
    with _one_dialog():
        comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
        comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(_OpenFileName)]
        comdlg32.GetOpenFileNameW.restype = wintypes.BOOL
        comdlg32.CommDlgExtendedError.restype = wintypes.DWORD

        buffer = ctypes.create_unicode_buffer(_PATH_CHARS)
        ofn = _OpenFileName()
        ofn.lStructSize = ctypes.sizeof(_OpenFileName)
        ofn.hwndOwner = _foreground_window()
        ofn.lpstrFile = ctypes.cast(buffer, ctypes.c_void_p)
        ofn.nMaxFile = _PATH_CHARS
        ofn.lpstrFilter = file_filter(suffixes)
        ofn.nFilterIndex = 1
        ofn.lpstrInitialDir = initial_dir or None
        ofn.Flags = _FLAGS
        if comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return buffer.value
        code = int(comdlg32.CommDlgExtendedError())
        if code:
            raise HubError("dialog_unavailable", f"The file dialog failed (0x{code:X}).", 500)
        return ""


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
        raise HubError("dialog_unavailable", f"The folder dialog failed (0x{code:X}).", 500)


def pick_folder(initial_dir: str = "") -> str:
    """The chosen folder, or "" if the user cancelled. Blocks until closed."""
    with _one_dialog():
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
