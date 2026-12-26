# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Readable names: ``<model>-<device>``, with ``-`` used only between the two."""

from __future__ import annotations

import re
from pathlib import Path

_UNSAFE = re.compile(r'[\s\-|<>:"/\\?*\x00-\x1f]+')
_GENERIC = {"model", "model_quantized", "job"}


def segment(text: str) -> str:
    """One part of a name: separators and characters not allowed in files become ``_``."""
    return _UNSAFE.sub("_", text.strip()).strip("_.") or "model"


def base_name(path: str | Path) -> str:
    """The file name; the parent folder's name when the file name says nothing."""
    p = Path(path)
    stem = p.name
    while Path(stem).suffix.lower() in {".onnx", ".zip", ".tflite", ".dlc", ".bin", ".pt", ".data"}:
        stem = Path(stem).stem
    if stem.lower() in _GENERIC and p.parent.name:
        stem = p.parent.name
    return segment(stem)


def task_name(model: str, device: str) -> str:
    return f"{segment(model)}-{segment(device)}"
