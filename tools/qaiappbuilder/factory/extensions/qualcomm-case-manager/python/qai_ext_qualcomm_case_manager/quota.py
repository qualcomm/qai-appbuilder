# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The last remaining-call count the service reported.

The Case API has no call that returns the quota. Some responses carry ``RemainingAPICalls``;
this module keeps the latest value (and when it was seen) so the dialog can show it without
spending a call. A response without the field leaves the stored value as it was; the age
tells the user how stale it is. An HTTP 429 is remembered too.
"""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any

from . import config

# the documented base limit is 500 calls a day; warn when little is left
LOW_THRESHOLD = 50
# a count older than this belongs to a previous quota day at the latest
STALE_SECONDS = 24 * 3600


def _file() -> Path:
    return config.data_dir() / "quota.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _store(data: dict[str, Any]) -> None:
    # a quota note that cannot be written only means the dialog shows "unknown"
    with contextlib.suppress(OSError):
        _file().write_text(json.dumps(data), encoding="utf-8")


def record(remaining: Any) -> None:
    """Remember the count of a response; anything but a whole number >= 0 is ignored."""
    if isinstance(remaining, bool) or not isinstance(remaining, int) or remaining < 0:
        return
    data = _load()
    data.update(remaining=remaining, at=time.time())
    _store(data)


def record_limited(retry_after: Any = None) -> None:
    """Remember that the service answered 429 (quota exceeded)."""
    data = _load()
    data.update(limited_at=time.time(), retry_after=str(retry_after or "")[:40])
    _store(data)


def snapshot(now: float | None = None) -> dict[str, Any]:
    """What the dialog shows: ``remaining`` (None = unknown), ``age_seconds``, ``level``.

    ``level``: ``unknown`` (never seen, or too old), ``limited`` (a 429 came after the last
    count), ``low`` (at or below LOW_THRESHOLD) or ``ok``.
    """
    now = time.time() if now is None else now
    data = _load()
    remaining = data.get("remaining")
    at = data.get("at")
    limited_at = data.get("limited_at")
    result: dict[str, Any] = {"remaining": None, "age_seconds": None, "level": "unknown"}
    if isinstance(remaining, int) and isinstance(at, (int, float)) and now - at < STALE_SECONDS:
        result.update(remaining=remaining, age_seconds=max(0, int(now - at)))
        result["level"] = "low" if remaining <= LOW_THRESHOLD else "ok"
    if isinstance(limited_at, (int, float)) and now - limited_at < STALE_SECONDS:
        # a 429 newer than the last count means the quota is used up right now
        if not isinstance(at, (int, float)) or limited_at >= at:
            result["level"] = "limited"
            result["retry_after"] = str(data.get("retry_after") or "")
    return result
