# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""What the routes and the agent tools do. All methods block; call them off the event loop."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from typing import Any

from . import library, naming
from .errors import HubError, from_sdk
from .sites import Settings, hub_client
from .tasks import FINISHED, TaskStore, read_json, write_json

COMPILE_SUFFIXES = (".onnx", ".pt", ".pt2", ".onnx.zip")
PROFILE_SUFFIXES = (".onnx", ".onnx.zip", ".tflite", ".dlc", ".bin")
# a single calibration data file, picked for a local conversion
DATASET_SUFFIXES = (".txt", ".zip", ".npz", ".npy", ".json", ".jsonl")
TARGET_RUNTIMES = ("qnn_dlc", "qnn_context_binary", "tflite", "onnx", "precompiled_qnn_onnx")


def is_model_file(value: str, suffixes: tuple[str, ...]) -> bool:
    return value.strip().lower().endswith(suffixes)


def looks_like_path(value: str) -> bool:
    return any(c in value for c in "/\\.")


def parse_input_specs(value: Any) -> dict[str, tuple[int, ...]] | None:
    """``{"x": [1, 3, 224, 224]}`` or ``"x:1,3,224,224; y:1,10"``."""
    if not value:
        return None
    try:
        if isinstance(value, str):
            value = dict(part.split(":", 1) for part in value.split(";") if part.strip())
        specs = {}
        for name, shape in value.items():
            if isinstance(shape, str):
                shape = shape.split(",")  # noqa: PLW2901 - normalised in place
            specs[str(name).strip()] = tuple(int(n) for n in shape)
        if not specs or any(not n or not s or min(s) <= 0 for n, s in specs.items()):
            raise ValueError  # noqa: TRY301 - shares the except below
    except (AttributeError, TypeError, ValueError) as exc:
        raise HubError("invalid_request", "Input shapes must look like name:1,3,224,224") from exc
    return specs


def check_external_data(model_path: Path) -> bool:
    """True if the ONNX file has external weights; all of them must be next to it."""
    import onnx  # noqa: PLC0415 - lazy: heavy or load-order dependent
    from onnx.external_data_helper import _get_all_tensors, uses_external_data  # noqa: PLC0415 - lazy: heavy or load-order dependent

    root = model_path.parent.resolve()
    found = False
    for tensor in _get_all_tensors(onnx.load(str(model_path), load_external_data=False)):
        if not uses_external_data(tensor):
            continue
        found = True
        locations = [e.value for e in tensor.external_data if e.key == "location"]
        location = locations[0] if len(locations) == 1 else ""
        relative = Path(location)
        if (
            not location
            or relative.is_absolute()
            or PureWindowsPath(location).is_absolute()
            or ".." in relative.parts
            or not (root / relative).resolve().is_relative_to(root)
        ):
            raise HubError(
                "invalid_model", "The ONNX external data must be files next to the model."
            )
    return found


def profile_report(profile: dict[str, Any]) -> dict[str, Any]:
    """Summary of a profile. AI Hub reports times in microseconds and memory in bytes."""
    summary = profile.get("execution_summary") or {}

    def ms(key: str) -> float | None:
        value = summary.get(key)
        return None if value is None else round(value / 1000, 3)

    def mb(key: str) -> float | None:
        value = summary.get(key)
        return None if value is None else round(value / 1048576, 1)

    units: dict[str, int] = {}
    for layer in profile.get("execution_detail") or []:
        unit = str(layer.get("compute_unit") or "UNKNOWN")
        units[unit] = units.get(unit, 0) + 1
    inference = ms("estimated_inference_time")
    return {
        "inference_ms": inference,
        "throughput_fps": round(1000 / inference, 1) if inference else None,
        "peak_memory_mb": mb("estimated_inference_peak_memory"),
        "first_load_ms": ms("first_load_time"),
        "first_load_memory_mb": mb("first_load_peak_memory"),
        "warm_load_ms": ms("warm_load_time"),
        "warm_load_memory_mb": mb("warm_load_peak_memory"),
        "layers_by_unit": units,
    }


_SYSTEMS = {"windows": "Windows", "android": "Android", "qc_linux": "Linux", "ubuntu": "Ubuntu"}


def _device_row(device: Any) -> dict[str, Any]:
    attrs: dict[str, str] = {}
    for attribute in device.attributes:
        key, _, value = attribute.partition(":")
        attrs.setdefault(key, value)  # the first chipset is the full name
    return {
        "name": device.name,
        "os": device.os,
        "system": _SYSTEMS.get(attrs.get("os", ""), attrs.get("os", "")),
        "htp": attrs.get("hexagon", ""),
        "chipset": attrs.get("chipset", ""),
    }


def _search_text(task: dict[str, Any]) -> str:
    inp, out = task.get("input") or {}, task.get("output") or {}
    values = (
        task.get("title"),
        task.get("kind"),
        task.get("state"),
        task.get("cloud_job_id"),
        inp.get("model"),
        inp.get("name"),
        inp.get("device"),
        out.get("model_id"),
        out.get("file"),
    )
    return " ".join(str(v) for v in values if v)


class Service:
    def __init__(self, settings: Settings, data_dir: Path, logger: Any) -> None:
        self.settings = settings
        self.data_dir = data_dir
        self.logger = logger
        self.tasks = TaskStore(data_dir / "tasks.json")
        self.cache = library.ModelCache()
        self._uploads_path = data_dir / "uploads.json"
        self._upload_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ai-hub")
        self.hub: Any = None  # the public model packages (modelhub.service.Service)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self.hub:
            self.hub.close()

    # -- lookups ---------------------------------------------------------

    def check_token(self, site: str | None) -> dict[str, Any]:
        """One small authenticated request; raises if the saved token does not work."""
        site = self.settings.site(site)
        with hub_client(self.settings, site) as client:
            client.get_models(limit=1)
        return {"site": site, "ok": True}

    def devices(self, site: str | None) -> list[dict[str, Any]]:
        with hub_client(self.settings, self.settings.site(site)) as client:
            devices = client.get_devices()
            return [_device_row(d) for d in devices]

    def models(self, site: str | None, *, refresh: bool = False, **filters: Any) -> dict[str, Any]:
        site = self.settings.site(site)

        def load() -> list[dict[str, Any]]:
            with hub_client(self.settings, site) as client:
                return library.fetch(client)

        key = (site, hash(self.settings.token(site)))
        result = library.query(self.cache.rows(key, load, refresh), **filters)
        return {"site": site, **result}

    # -- submitting ------------------------------------------------------

    def submit(
        self,
        kind: str,
        *,
        site: str | None,
        model: str,
        device: str,
        name: str = "",
        target_runtime: str = "",
        input_specs: Any = None,
    ) -> dict[str, Any]:
        """Start a compile or profile job; upload and submission run in the background."""
        site = self.settings.site(site)
        model, device = str(model or "").strip(), str(device or "").strip()
        if kind not in ("compile", "profile"):
            raise HubError("invalid_request", f"Unknown job kind: {kind}")
        if not model or not device:
            raise HubError("invalid_request", "A model and a device are required.")
        if target_runtime and target_runtime not in TARGET_RUNTIMES:
            raise HubError(
                "invalid_request", f"Target runtime must be one of {', '.join(TARGET_RUNTIMES)}"
            )
        specs = parse_input_specs(input_specs)
        if not self.settings.token(site):
            with hub_client(self.settings, site):
                pass  # raises token_missing before a task is recorded
        path = None
        if looks_like_path(model):
            suffixes = COMPILE_SUFFIXES if kind == "compile" else PROFILE_SUFFIXES
            path = Path(model).expanduser()
            if not is_model_file(model, suffixes):
                raise HubError("invalid_model", f"{kind} accepts {', '.join(suffixes)} files.")
            if not path.is_file():
                raise HubError("invalid_model", f"Model file not found: {model}")
        task = self.tasks.create(
            kind,
            site=site,
            input={
                "model": model,
                "device": device,
                "name": naming.segment(name)
                if name.strip()
                else (naming.base_name(path) if path else ""),
                "target_runtime": target_runtime if kind == "compile" else "",
            },
        )
        self._pool.submit(self._guard, task["id"], lambda: self._submit(task, path, specs))
        return task

    def _guard(self, task_id: str, work: Callable[[], None]) -> None:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - recorded on the task
            error = from_sdk(exc)
            self.logger.warning("task %s failed: %s (%s)", task_id, error.code, type(exc).__name__)
            self.tasks.update(task_id, state="failed", error=error.message)

    def _submit(self, task: dict[str, Any], path: Path | None, specs: Any) -> None:
        inp, site = dict(task["input"]), task["site"]
        with hub_client(self.settings, site) as client:
            devices = client.get_devices(name=inp["device"])
            device = next((d for d in devices if d.name == inp["device"]), None)
            if device is None:
                raise HubError(
                    "invalid_request", f"Device not available on this site: {inp['device']}"
                )
            if path is None:
                model = client.get_model(inp["model"])
                inp["name"] = inp["name"] or self._source_name(client, model)
            else:
                self.tasks.update(task["id"], state="uploading")
                model = self._upload(client, site, path, inp["name"])
            title = naming.task_name(inp["name"], inp["device"])
            if task["kind"] == "compile":
                options = (
                    f"--target_runtime {inp['target_runtime']}" if inp["target_runtime"] else ""
                )
                job = client.submit_compile_job(
                    model=model, device=device, name=title, input_specs=specs, options=options
                )
            else:
                job = client.submit_profile_job(model=model, device=device, name=title)
            self.tasks.update(
                task["id"],
                state="running",
                input=inp,
                title=title,
                cloud_job_id=job.job_id,
                url=job.url,
            )
        self.cache.clear()

    def _source_name(self, client: Any, model: Any) -> str:
        """The model name behind a model id (a job result is named after the job)."""
        seen: set[str] = set()
        while (producer := getattr(model, "_producer_id", None)) and producer not in seen:
            seen.add(producer)
            job = client.get_job(producer)
            source = getattr(job, "model", None)
            if source is None:
                break
            model = source
        return naming.base_name(model.name)

    def _upload(self, client: Any, site: str, path: Path, name: str) -> Any:
        """Upload, or reuse the model already uploaded from the same content and name."""
        embed = path.suffix.lower() == ".onnx" and check_external_data(path)
        digest = hashlib.sha256()
        files = [path]
        if embed:  # the weights are part of the content
            files += sorted(p for p in path.parent.iterdir() if p.is_file() and p != path)
        for file in files:
            with file.open("rb") as stream:
                while chunk := stream.read(1 << 20):
                    digest.update(chunk)
        key = f"{site}:{digest.hexdigest()}:{name}"
        with self._upload_lock:
            known = read_json(self._uploads_path, {})
        if key in known:
            try:
                return client.get_model(known[key])
            except Exception:  # noqa: BLE001, S110 - deleted or another account: upload again
                pass
        if embed:
            import onnx  # noqa: PLC0415 - lazy: heavy or load-order dependent

            with tempfile.TemporaryDirectory() as temporary:
                single = Path(temporary) / f"{name}.onnx"
                onnx.save(onnx.load(str(path)), str(single), save_as_external_data=False)
                model = client.upload_model(str(single), name=name)
        else:
            model = client.upload_model(str(path), name=name)
        with self._upload_lock:
            known = read_json(self._uploads_path, {})
            known[key] = model.model_id
            write_json(self._uploads_path, known)
        return model

    # -- status ----------------------------------------------------------

    def notices(self) -> dict[str, Any]:
        """Refresh the running cloud jobs of all sites and hand out what has ended."""
        for task in self.tasks.list():
            if task["state"] not in FINISHED and task.get("cloud_job_id"):
                try:
                    self.task(task["id"])
                except HubError as exc:
                    self.logger.debug("task %s not refreshed: %s", task["id"], exc.code)
        items = self.tasks.claim_notices()
        active = any(t["state"] not in FINISHED for t in self.tasks.list())
        if self.hub:
            items += self.hub.notices()
            active = active or self.hub.active()
        return {"items": items, "active": active}

    def task(self, task_id: str) -> dict[str, Any]:
        """One task, refreshed from the cloud if its job is still running."""
        # the poller, the task page and chat may ask at once: one report download at a time
        with self._refresh_lock:
            return self._refreshed(task_id)

    def _refreshed(self, task_id: str) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if task is None:
            raise HubError("not_found", "Task not found.", 404)
        if task["state"] in FINISHED or not task.get("cloud_job_id"):
            return task
        with hub_client(self.settings, task["site"]) as client:
            job = client.get_job(task["cloud_job_id"])
            status = job.get_status()
            if not status.finished:
                return self.tasks.update(task_id, cloud_state=status.code)
            if not status.success:
                return self.tasks.update(
                    task_id,
                    state="failed",
                    cloud_state=status.code,
                    error=status.message or status.code,
                )
            if task["kind"] == "compile":
                target = job.get_target_model()
                output = {
                    "model_id": target.model_id,
                    "type": library.type_label(target.model_type),
                }
            else:
                profile = job.download_profile()
                report = self._report_path(task_id)
                write_json(report, profile)
                output = {**profile_report(profile), "report_file": str(report)}
        self.cache.clear()
        return self.tasks.update(task_id, state="done", cloud_state=status.code, output=output)

    def task_list(
        self,
        site: str | None = None,
        *,
        q: str = "",
        kind: str = "",
        page: int = 1,
        page_size: int = 10,
    ) -> dict[str, Any]:
        """One page of a site's tasks, newest first; running cloud jobs are refreshed first."""
        site = self.settings.site(site)
        tasks = []
        for task in self.tasks.list():
            if task.get("site") != site:
                continue
            if task["state"] not in FINISHED and task.get("cloud_job_id"):
                try:
                    task = self.task(task["id"])  # noqa: PLW2901 - normalised in place
                except HubError as exc:
                    task["refresh_error"] = exc.message
            tasks.append(task)
        # "active" covers every page: the window keeps polling while it is true
        active = any(t["state"] not in FINISHED for t in tasks)
        needle = library.normalize(q)
        found = [
            t
            for t in tasks
            if (not kind or t.get("kind") == kind)
            and (not needle or needle in library.normalize(_search_text(t)))
        ]
        return {**library.paginate(found, page, page_size), "active": active}

    def delete_tasks(self, task_id: str | None = None, site: str | None = None) -> dict[str, Any]:
        """Delete one finished task, or all of one site. Downloaded models are kept."""
        if task_id is None:
            site = self.settings.site(site)  # never clears the site that is not shown
        removed = self.tasks.remove(task_id, site)
        if task_id is not None and not removed:
            if self.tasks.get(task_id) is None:
                raise HubError("not_found", "Task not found.", 404)
            raise HubError("task_running", "A running task cannot be deleted.", 409)
        for key in removed:
            self._report_path(key).unlink(missing_ok=True)
        return {"deleted": len(removed)}

    def report(self, task_id: str) -> Any:
        """The raw profile of a finished profile task."""
        # only ids of known tasks reach the file system
        report = None
        if self.tasks.get(task_id) is not None:
            report = read_json(self._report_path(task_id), None)
        if report is None:
            raise HubError("not_found", "This task has no profile report.", 404)
        return report

    def _report_path(self, task_id: str) -> Path:
        return self.data_dir / "reports" / f"{task_id}.json"

    # -- downloading -----------------------------------------------------

    def download(self, site: str | None, model_id: str) -> dict[str, Any]:
        """Save a compiled model to <download_dir>/<name>/compiled/<name>-<device>.<ext>."""
        site = self.settings.site(site)
        model_id = str(model_id or "").strip()
        if not model_id:
            raise HubError("invalid_request", "A model id is required.")
        row = next(
            (
                r
                for r in self.models(site, q=model_id, show_intermediate=True)["items"]
                if r["model_id"] == model_id
            ),
            None,
        ) or next(
            (
                r
                for r in self.models(site, q=model_id, show_intermediate=True, refresh=True)[
                    "items"
                ]
                if r["model_id"] == model_id
            ),
            None,
        )
        if row is None:
            raise HubError("not_found", "Model not found in this account.", 404)
        name = naming.base_name(row["name"])
        stem = naming.task_name(name, row["device"]) if row["device"] else name
        task = self.tasks.create(
            "download", site=site, input={"model": model_id, "name": name}, title=stem
        )
        folder = self.settings.download_dir() / name / "compiled"
        self._pool.submit(
            self._guard, task["id"], lambda: self._download(task, model_id, folder, stem)
        )
        return task

    def _download(self, task: dict[str, Any], model_id: str, folder: Path, stem: str) -> None:
        self.tasks.update(task["id"], state="running")
        folder.mkdir(parents=True, exist_ok=True)
        with (
            hub_client(self.settings, task["site"]) as client,
            tempfile.TemporaryDirectory(dir=folder) as temporary,
        ):
            # the SDK adds the extension that matches the model type
            saved = Path(client.get_model(model_id).download(str(Path(temporary) / stem)))
            suffix = (
                saved.name[len(stem) :] if saved.name.startswith(stem) else "".join(saved.suffixes)
            )
            target = folder / f"{stem}{suffix}"
            number = 2
            while target.exists():
                target = folder / f"{stem}_{number}{suffix}"
                number += 1
            shutil.move(str(saved), str(target))
        self.tasks.update(task["id"], state="done", output={"file": str(target)})
