# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Task records, kept on disk so they survive a restart."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MAX_TASKS = 200
FINISHED = ("done", "failed", "canceled")


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class TaskStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {t["id"]: t for t in read_json(path, [])}
        # work that ran inside the previous process cannot be resumed; a cloud
        # job can, because its id is stored
        for task in self._tasks.values():
            if task["state"] not in FINISHED and not task.get("cloud_job_id"):
                task.update(state="failed", error="interrupted by a restart")
        if self._tasks:
            write_json(self._path, list(self._tasks.values()))

    def _save(self) -> None:
        extra = len(self._tasks) - MAX_TASKS
        if extra > 0:
            for key in [k for k, t in self._tasks.items() if t["state"] in FINISHED][:extra]:
                del self._tasks[key]
        write_json(self._path, list(self._tasks.values()))

    def create(self, kind: str, **fields: Any) -> dict[str, Any]:
        task = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "state": "preparing",
            "notify": True,  # the user has not been told how it ended
            "created_at": time.time(),
            **fields,
        }
        with self._lock:
            self._tasks[task["id"]] = task
            self._save()
        return dict(task)

    def update(self, task_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            task = self._tasks[task_id]
            task.update(fields)
            self._save()
            return dict(task)

    def claim_notices(self) -> list[dict[str, Any]]:
        """Tasks that ended and were not announced yet; each is handed out once."""
        with self._lock:
            ended = [
                task
                for task in self._tasks.values()
                if task.get("notify") and task["state"] in ("done", "failed")
            ]
            for task in ended:
                task["notify"] = False
            if ended:
                write_json(self._path, list(self._tasks.values()))
            return [dict(task) for task in ended]

    def remove(self, task_id: str | None = None, site: str | None = None) -> list[str]:
        """Delete one finished task, or all finished ones (of one site); returns the ids."""
        with self._lock:
            keys = [
                key
                for key, task in self._tasks.items()
                if task["state"] in FINISHED
                and task_id in (None, key)
                and site in (None, task.get("site"))
            ]
            for key in keys:
                del self._tasks[key]
            if keys:
                write_json(self._path, list(self._tasks.values()))
            return keys

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None

    def list(self) -> list[dict[str, Any]]:
        """Newest first."""
        with self._lock:
            return [dict(t) for t in reversed(list(self._tasks.values()))]
