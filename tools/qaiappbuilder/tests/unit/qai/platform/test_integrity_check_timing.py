# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Start-up logs how long the whole-file ``integrity_check`` took."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from qai.platform.logging import configure_logging
from qai.platform.persistence import Database

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_integrity_check_duration_is_logged(tmp_path: Path) -> None:
    path = tmp_path / "qai.db"
    first = Database(path=path)
    await first.start()  # creates the file; no check on a fresh DB
    await first.close()

    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json")
    try:
        again = Database(path=path)
        await again.start()
        await again.close()
    finally:
        configure_logging(stream=io.StringIO())

    events = [
        rec for rec in (json.loads(x) for x in stream.getvalue().splitlines() if x.startswith("{"))
        if rec.get("event") == "database.integrity_check_timing"
    ]
    assert len(events) == 1
    evt = events[0]
    assert evt["level"] == "INFO" and evt["result"] == "ok"
    assert evt["db_bytes"] == path.stat().st_size
    assert evt["duration_ms"] >= 0
