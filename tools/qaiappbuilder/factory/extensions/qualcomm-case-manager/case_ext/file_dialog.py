# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------


"""The system "open file" dialog, so the user picks attachments instead of typing paths.

The app runs on the user's own computer and the backend is started by the desktop shell in
the same session, so a native dialog opened here is visible to the user and returns the real
path of the original file: nothing is copied. The installed Python has no tkinter, so this
calls ``GetOpenFileNameW`` from ``comdlg32`` through ``ctypes``.

The dialog is modal and blocks its thread, so callers run :func:`pick_files` in a worker
thread (a normal route handler already is). Only one dialog can be open at a time.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from pathlib import Path

#: Room for the paths of a multi-selection (UTF-16 code units).
_BUFFER_CHARS = 64 * 1024

_OFN_ALLOWMULTISELECT = 0x00000200
_OFN_EXPLORER = 0x00080000
_OFN_FILEMUSTEXIST = 0x00001000
_OFN_PATHMUSTEXIST = 0x00000800
_OFN_NOCHANGEDIR = 0x00000008
_CDERR_BUFFER_TOO_SMALL = 0x3003  # FNERR_BUFFERTOOSMALL

_lock = threading.Lock()


class DialogUnavailableError(Exception):
    """No native dialog can be shown here (not Windows, or the call failed to start)."""


class DialogBusyError(Exception):
    """A file dialog is already open."""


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


def available() -> bool:
    """Can this process show a native file dialog (Windows only)?"""
    return sys.platform == "win32"


def parse_selection(buffer: str) -> list[str]:
    """The paths in an Explorer-style multi-select buffer.

    ``dir\\0name1\\0name2\\0\\0`` for several files, ``full path\\0\\0`` for one.
    """
    parts = [p for p in buffer.split("\0") if p]
    if not parts:
        return []
    if len(parts) == 1:
        return [parts[0]]
    folder = parts[0]
    return [str(Path(folder) / name) for name in parts[1:]]


def pick_files(title: str = "", initial_dir: str = "") -> list[str]:
    """Show the dialog and return the chosen absolute paths ([] if the user cancelled).

    Raises :class:`DialogUnavailableError` when there is no native dialog, and
    :class:`DialogBusyError` when one is already open.
    """
    if not available():
        raise DialogUnavailableError("native file dialog is only available on Windows")
    if not _lock.acquire(blocking=False):
        raise DialogBusyError("a file dialog is already open")
    try:
        comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
        comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(_OpenFileName)]
        comdlg32.GetOpenFileNameW.restype = wintypes.BOOL
        comdlg32.CommDlgExtendedError.restype = wintypes.DWORD

        buffer = ctypes.create_unicode_buffer(_BUFFER_CHARS)
        ofn = _OpenFileName()
        ofn.lStructSize = ctypes.sizeof(_OpenFileName)
        # The backend is a background process: Windows may keep a window it opens behind the
        # app. The user has just clicked in the app, so the foreground window is the app's;
        # owning the dialog to it keeps the dialog on top and the app disabled meanwhile.
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        ofn.hwndOwner = user32.GetForegroundWindow()
        ofn.lpstrFile = ctypes.cast(buffer, ctypes.c_void_p)
        ofn.nMaxFile = _BUFFER_CHARS
        ofn.lpstrFilter = "All files (*.*)\0*.*\0\0"
        ofn.nFilterIndex = 1
        ofn.lpstrTitle = title or None
        ofn.lpstrInitialDir = initial_dir or None
        ofn.Flags = (
            _OFN_EXPLORER
            | _OFN_ALLOWMULTISELECT
            | _OFN_FILEMUSTEXIST
            | _OFN_PATHMUSTEXIST
            | _OFN_NOCHANGEDIR  # do not move the backend's working directory
        )
        if comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return parse_selection(ctypes.wstring_at(buffer, _BUFFER_CHARS))
        code = int(comdlg32.CommDlgExtendedError())
        if code == 0:
            return []  # the user cancelled
        if code == _CDERR_BUFFER_TOO_SMALL:
            raise DialogUnavailableError("too many files were selected")
        raise DialogUnavailableError(f"the file dialog failed (0x{code:X})")
    finally:
        _lock.release()
