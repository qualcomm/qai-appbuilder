# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Persistent per-extension switches: disabled and sandbox (``<data>/extension/state.json``).

Document shape::

    {"version": 2, "disabled": ["a-ext"], "sandbox": {"b-ext": true}}

Both keys are per extension; ``sandbox`` holds only the choices the user made (no entry =
the manifest default).

Settings values are NOT here any more: they live where MB keeps them
(``<data>/extension/config/<name>.json``, see :mod:`.config_values`).

A missing or unreadable file reads as "nothing disabled" (an unreadable file
is logged and left in place until the next successful write). Writes are
atomic (temp file + replace). Stdlib only; thread-safe.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Final

__all__ = ["ExtensionStateStore"]

logger = logging.getLogger("qai.platform.user_extensions")

_VERSION: Final[int] = 2


class ExtensionStateStore:
    """Read / write the switches file. Every read goes to disk (tiny file)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def is_disabled(self, name: str) -> bool:
        return name in self._read()["disabled"]

    def disabled(self) -> frozenset[str]:
        return frozenset(self._read()["disabled"])

    def set_disabled(self, name: str, disabled: bool) -> None:
        with self._lock:
            doc = self._read()
            names = set(doc["disabled"])
            if disabled:
                names.add(name)
            else:
                names.discard(name)
            doc["disabled"] = sorted(names)
            self._write(doc)

    def sandbox(self, name: str) -> bool | None:
        """The user's choice for ``name``; ``None`` = the manifest's default."""
        return self._read()["sandbox"].get(name)

    def set_sandbox(self, name: str, enabled: bool) -> None:
        with self._lock:
            doc = self._read()
            doc["sandbox"][name] = enabled
            self._write(doc)

    def forget(self, name: str) -> None:
        """Drop everything stored for ``name`` (uninstall with data removal)."""
        with self._lock:
            doc = self._read()
            doc["disabled"] = [n for n in doc["disabled"] if n != name]
            doc["sandbox"].pop(name, None)
            self._write(doc)

    def _read(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"version": _VERSION, "disabled": [], "sandbox": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty
        except (OSError, ValueError):
            logger.warning("user_extensions.state_unreadable path=%s", self._path, exc_info=True)
            return empty
        if not isinstance(raw, dict):
            return empty
        disabled = raw.get("disabled")
        sandbox = raw.get("sandbox")
        return {
            "version": _VERSION,
            "disabled": [n for n in disabled if isinstance(n, str)]
            if isinstance(disabled, list)
            else [],
            "sandbox": {k: v for k, v in sandbox.items() if isinstance(v, bool)}
            if isinstance(sandbox, dict)
            else {},
        }

    def _write(self, doc: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".extensions.", suffix=".json", dir=self._path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
