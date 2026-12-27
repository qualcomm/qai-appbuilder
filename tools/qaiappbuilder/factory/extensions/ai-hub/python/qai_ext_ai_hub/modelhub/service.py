# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Search the catalog; download a package and unpack it.

A package is saved to ``<download folder>/<model>/hub/v<release>/<package>/``, so different
releases, runtimes, precisions and chips never overwrite each other.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ..errors import HubError
from ..sites import Settings
from . import net
from .catalog import Catalog, detect_chipset, plain, safe_name
from .tasks import FINISHED, TaskStore

#: written inside a package folder once it is complete
MARKER = ".package.json"
MODEL_SUFFIXES = (".onnx", ".dlc", ".bin", ".tflite", ".gguf")
MAX_UNPACKED_BYTES = 60 * 1024**3
CHUNK = 1 << 20


class _CanceledError(Exception):
    pass


def model_files(folder: Path) -> list[str]:
    found = (p for p in folder.rglob("*") if p.suffix.lower() in MODEL_SUFFIXES and p.is_file())
    return sorted(p.as_posix() for p in found)


def unpack(archive: Path, target: Path) -> Path:
    """Unpack into ``target`` and return the package root (the single top folder, if any)."""
    try:
        with zipfile.ZipFile(archive) as bundle:
            total = 0
            for info in bundle.infolist():
                name = info.filename.replace("\\", "/")
                parts = PurePosixPath(name).parts
                absolute = name.startswith("/") or bool(PureWindowsPath(name).drive)
                if absolute or ".." in parts or ":" in name:
                    raise HubError("bad_package", "The package contains an unsafe path.", 502)
                total += info.file_size
            if total > min(MAX_UNPACKED_BYTES, shutil.disk_usage(target.parent).free):
                raise HubError("no_space", "Not enough disk space to unpack the package.", 507)
            bundle.extractall(target)
    except zipfile.BadZipFile:
        raise HubError("bad_package", "The downloaded file is not a valid zip.", 502) from None
    entries = list(target.iterdir())
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else target


class Service:
    def __init__(self, ctx: Any, data_dir: Path) -> None:
        self._ctx = ctx
        self.data_dir = data_dir
        self.logger = ctx.logger
        self.catalog = Catalog(data_dir / "catalog", self._proxy)
        self.tasks = TaskStore(data_dir / "tasks.json")
        self._cancel: dict[str, threading.Event] = {}
        self._start_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="model-hub")

    def close(self) -> None:
        for event in self._cancel.values():
            event.set()
        self._pool.shutdown(wait=False, cancel_futures=True)

    # -- settings --------------------------------------------------------

    def _setting(self, key: str) -> str:
        return str((self._ctx.host_settings() or {}).get(key) or "").strip()

    def _proxy(self) -> str | None:
        provider = getattr(self._ctx, "proxy_url", None)
        return provider() if provider else None

    def download_dir(self) -> Path:
        """Shared with the cloud pages."""
        return Settings(self._ctx).download_dir()

    def host(self) -> dict[str, Any]:
        return {"release": self._setting("release"), "chipset": detect_chipset()}

    def notices(self) -> list[dict[str, Any]]:
        """Downloads that ended since the last call, shaped like the cloud task notices."""
        return [
            task
            | {
                "kind": "download",
                "source": "modelhub",
                "title": f"{task['model_id']} {task['runtime']} {task['precision']}",
            }
            for task in self.tasks.claim_notices()
        ]

    def active(self) -> bool:
        return any(t["state"] not in FINISHED for t in self.tasks.list())

    # -- catalog ---------------------------------------------------------

    def releases(self) -> dict[str, Any]:
        return {"items": self.catalog.versions(), "selected": self._setting("release")}

    def models(
        self,
        *,
        q: str = "",
        use_case: str = "",
        page: int = 1,
        page_size: int = 10,
        refresh: bool = False,
    ) -> dict[str, Any]:
        manifest = self.catalog.release(self._setting("release"), refresh)
        rows = [
            {
                "id": m.get("id"),
                "name": m.get("display_name") or m.get("id"),
                "use_case": plain(m.get("use_case"), "MODEL_USE_CASE_"),
                "runtimes": [plain(r, "RUNTIME_") for r in m.get("supported_runtimes") or []],
                "available": bool((m.get("manifest_urls") or {}).get("release_assets")),
            }
            for m in manifest["models"]
        ]
        use_cases = sorted({r["use_case"] for r in rows if r["use_case"]})

        def key(text: str) -> str:
            return "".join(c for c in text.lower() if c not in " -_")

        wanted = key(q)
        rows = [
            r
            for r in rows
            if (not use_case or r["use_case"] == use_case)
            and wanted in key(f"{r['id']} {r['name']} {r['use_case']}")
        ]
        rows.sort(key=lambda r: (not r["available"], str(r["name"]).lower()))
        size = min(max(page_size, 1), 100)
        pages = max((len(rows) + size - 1) // size, 1)
        page = min(max(page, 1), pages)
        return {
            "release": manifest["version"],
            "items": rows[(page - 1) * size : page * size],
            "total": len(rows),
            "page": page,
            "pages": pages,
            "use_cases": use_cases,
        }

    def _package_dir(self, release: str, model_id: str, file: str) -> Path:
        stem = safe_name(file.removesuffix(".zip"))
        return self.download_dir() / safe_name(model_id) / "hub" / f"v{release}" / stem

    def packages(self, model_id: str, chipset: str = "") -> dict[str, Any]:
        """Packages usable on ``chipset`` ("" = all); those not tied to a chip always are."""
        manifest = self.catalog.release(self._setting("release"))
        rows = self.catalog.assets(manifest, model_id)
        names = self.catalog.chipsets(manifest)
        items = []
        for row in rows:
            if chipset and row["chipset"] not in ("", chipset):
                continue
            folder = self._package_dir(manifest["version"], model_id, row["file"])
            done = (folder / MARKER).is_file()
            items.append(
                {k: v for k, v in row.items() if k != "url"}
                | {
                    "chipset_name": names.get(row["chipset"], row["chipset"]),
                    "folder": folder.as_posix() if done else "",
                    "files": model_files(folder) if done else [],
                }
            )
        chips = sorted({r["chipset"] for r in rows if r["chipset"]})
        return {
            "model_id": model_id,
            "release": manifest["version"],
            "items": items,
            "chipsets": [{"id": c, "name": names.get(c, c)} for c in chips],
        }

    # -- downloading -----------------------------------------------------

    def download(self, model_id: str, file: str) -> dict[str, Any]:
        """Start (or join) the download of one package; it runs in the background."""
        manifest = self.catalog.release(self._setting("release"))
        row = next(
            (r for r in self.catalog.assets(manifest, model_id) if r["file"] == file), None
        )
        if row is None:
            raise HubError("not_found", "This model has no such package.", 404)
        folder = self._package_dir(manifest["version"], model_id, file)
        with self._start_lock:
            for task in self.tasks.list():
                if task["state"] not in FINISHED and task.get("folder") == folder.as_posix():
                    return task
            task = self.tasks.create(
                model_id=model_id,
                file=file,
                runtime=row["runtime"],
                precision=row["precision"],
                release=manifest["version"],
                folder=folder.as_posix(),
                received=0,
                size=0,
            )
            if (folder / MARKER).is_file():
                # nothing was waited for: no popup
                self.tasks.update(task["id"], state="done", notify=False, files=model_files(folder))
                return self.task(task["id"])
            if folder.exists():
                where = folder.as_posix()
                message = f"{where} exists but is not a complete package. Remove it first."
                self.tasks.update(task["id"], state="failed", error=message)
                return self.task(task["id"])
            self._cancel[task["id"]] = threading.Event()
        self._pool.submit(self._run, task["id"], row, folder)
        return task

    def _run(self, task_id: str, row: dict[str, Any], folder: Path) -> None:
        try:
            self._fetch(task_id, row, folder)
        except _CanceledError:
            self.tasks.update(task_id, state="canceled")
        except HubError as error:
            self.tasks.update(task_id, state="failed", error=error.message)
        except Exception as exc:  # noqa: BLE001 - recorded on the task
            self.logger.warning("download %s failed: %s", task_id, type(exc).__name__)
            text = "Cannot write to the download folder." if isinstance(exc, OSError) else "Failed."
            self.tasks.update(task_id, state="failed", error=text)
        finally:
            self._cancel.pop(task_id, None)

    def _fetch(self, task_id: str, row: dict[str, Any], folder: Path) -> None:
        cancel = self._cancel[task_id]
        folder.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".tmp-") as temporary:
            archive = Path(temporary) / row["file"]
            with net.open_url(row["url"], self._proxy()) as response, archive.open("wb") as out:
                size = int(response.headers.get("Content-Length") or 0)
                if size > shutil.disk_usage(temporary).free:
                    raise HubError("no_space", "Not enough disk space.", 507)
                self.tasks.update(task_id, state="running", size=size)
                received, shown = 0, 0.0
                while True:
                    if cancel.is_set():
                        raise _CanceledError
                    try:
                        chunk = response.read(CHUNK)
                    except OSError:
                        raise HubError(
                            "upstream_unavailable", "The connection was lost.", 502
                        ) from None
                    if not chunk:
                        break
                    out.write(chunk)
                    received += len(chunk)
                    if time.monotonic() - shown >= 1:
                        shown = time.monotonic()
                        self.tasks.update(task_id, save=False, received=received)
            if size and received != size:
                raise HubError("incomplete", "The download was cut short. Try again.", 502)
            self.tasks.update(task_id, state="unpacking", received=received)
            root = unpack(archive, Path(temporary) / "content")
            if cancel.is_set():
                raise _CanceledError
            (root / MARKER).write_text(json.dumps({"url": row["url"]}), encoding="utf-8")
            root.replace(folder)  # the folder appears only when it is complete
        self.tasks.update(task_id, state="done", files=model_files(folder))

    # -- tasks -----------------------------------------------------------

    def task(self, task_id: str) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if task is None:
            raise HubError("not_found", "No such task.", 404)
        return task

    def task_list(self, q: str = "", page: int = 1, page_size: int = 10) -> dict[str, Any]:
        every = self.tasks.list()
        wanted = q.strip().lower()
        rows = [
            t
            for t in every
            if wanted in f"{t['model_id']} {t['runtime']} {t['precision']} {t['state']}".lower()
        ]
        size = min(max(page_size, 1), 100)
        pages = max((len(rows) + size - 1) // size, 1)
        page = min(max(page, 1), pages)
        return {
            "items": rows[(page - 1) * size : page * size],
            "total": len(rows),
            "page": page,
            "pages": pages,
            "active": any(t["state"] not in FINISHED for t in every),
        }

    def cancel(self, task_id: str) -> dict[str, Any]:
        self.task(task_id)
        event = self._cancel.get(task_id)
        if event:
            event.set()
        return self.task(task_id)

    def delete_tasks(self, task_id: str | None = None) -> dict[str, Any]:
        if task_id is not None and self.task(task_id)["state"] not in FINISHED:
            raise HubError("task_running", "Cancel the download first.", 409)
        return {"deleted": self.tasks.remove(task_id)}
