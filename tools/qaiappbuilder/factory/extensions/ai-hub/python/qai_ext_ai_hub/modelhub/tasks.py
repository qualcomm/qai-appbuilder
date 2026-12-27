# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Download records, kept on disk so they survive a restart."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MAX_TASKS = 200
FINISHED = ("done", "failed", "canceled")


class TaskStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = []
        self._tasks: dict[str, dict[str, Any]] = {t["id"]: t for t in saved}
        for task in self._tasks.values():  # a download cannot continue after a restart
            if task["state"] not in FINISHED:
                task.update(state="failed", error="interrupted by a restart")
        if self._tasks:
            self._write()

    def _write(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.tmp")
        temporary.write_text(
            json.dumps(list(self._tasks.values()), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        temporary.replace(self._path)

    def create(self, **fields: Any) -> dict[str, Any]:
        task = {
            "id": uuid.uuid4().hex[:12],
            "state": "preparing",
            "notify": True,  # the user has not been told how it ended
            "created_at": time.time(),
        }
        task.update(fields)
        with self._lock:
            self._tasks[task["id"]] = task
            old = [k for k, t in self._tasks.items() if t["state"] in FINISHED]
            for key in old[: max(len(self._tasks) - MAX_TASKS, 0)]:
                del self._tasks[key]
            self._write()
        return dict(task)

    def update(self, task_id: str, *, save: bool = True, **fields: Any) -> None:
        """``save=False`` for progress: kept in memory only."""
        with self._lock:
            self._tasks[task_id].update(fields)
            if save:
                self._write()

    def claim_notices(self) -> list[dict[str, Any]]:
        """Downloads that ended and were not announced yet; each is handed out once."""
        with self._lock:
            ended = [
                task
                for task in self._tasks.values()
                if task.get("notify") and task["state"] in ("done", "failed")
            ]
            for task in ended:
                task["notify"] = False
            if ended:
                self._write()
            return [dict(task) for task in ended]

    def remove(self, task_id: str | None = None) -> int:
        """Delete one finished record, or all finished ones. Files are kept."""
        with self._lock:
            keys = [
                key
                for key, task in self._tasks.items()
                if task["state"] in FINISHED and task_id in (None, key)
            ]
            for key in keys:
                del self._tasks[key]
            if keys:
                self._write()
            return len(keys)

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None

    def list(self) -> list[dict[str, Any]]:
        """Newest first."""
        with self._lock:
            return [dict(t) for t in reversed(list(self._tasks.values()))]
