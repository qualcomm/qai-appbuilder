# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Receipts: an existing file stops an accidental replay of a write."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import CaseError


def _dump(path: Path, data: dict, mode: str) -> None:
    with path.open(mode, encoding="utf-8") as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


class Receipt:
    def __init__(self, path: Path, operation: str, intent: dict[str, Any]):
        self.path = Path(path)
        self.data: dict[str, Any] = {
            "operation": operation,
            "status": "started",
            "started_at": datetime.now(UTC).isoformat(),
            **intent,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _dump(self.path, self.data, "x")
        except FileExistsError:
            raise CaseError(
                "A receipt for this operation already exists. Check the case on the server "
                "before writing again.",
                uncertain=True,
            ) from None

    def save(self, **changes: Any) -> None:
        self.data.update(changes)
        try:
            _dump(self.path, self.data, "w")
        except OSError:
            raise CaseError(
                "Could not save the receipt. Keep the known result shown here.",
                uncertain=True,
                details={"known_result": self.data},
            ) from None
