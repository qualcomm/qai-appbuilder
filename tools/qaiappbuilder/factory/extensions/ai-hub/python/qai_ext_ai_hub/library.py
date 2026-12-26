# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The models of an account, with the model name and target device behind each.

The platform can neither search models nor tell a model's device, so both lists
(models and jobs) are fetched whole and joined here: a compiled model names the
job that produced it, and the job has the source model and the device.
"""

from __future__ import annotations

import re
import threading
from typing import Any

_PAGE = 100
# Safety limit of one listing: the lists are newest first, and a job that is cut
# off is still looked up on its own.
_MAX_ITEMS = 2000
_TYPE_LABELS = {
    "TORCHSCRIPT": "TorchScript",
    "TFLITE": "TFLite",
    "ONNX": "ONNX",
    "AIMET_ONNX": "AIMET ONNX",
    "QNN_DLC": "QNN DLC",
    "QNN_CONTEXT_BINARY": "QNN context binary",
    "QNN_LIB_AARCH64_ANDROID": "QNN library (Android)",
    "QNN_LIB_X86_64_LINUX": "QNN library (Linux x64)",
    "TORCH_EXPORTED_PROGRAM": "Torch exported program",
}


def type_label(model_type: Any) -> str:
    name = getattr(model_type, "name", str(model_type))
    return _TYPE_LABELS.get(name, name)


def _pages(client: Any, call: Any, field: str, **filters: Any) -> list[Any]:
    items: list[Any] = []
    while True:
        response = client._api_call(call, offset=len(items), limit=_PAGE, **filters)
        batch = list(getattr(response, field))
        items.extend(batch)
        if not batch or len(items) >= min(response.total_query_count, _MAX_ITEMS):
            return items


def _job_info(pb: Any) -> tuple[str, dict[str, Any]]:
    """(job id, source model, device and result) of one job in the bulk list."""
    kind = pb.WhichOneof("job")
    detail = getattr(pb, kind)
    job_id = getattr(detail, f"{kind}_id", "") or getattr(detail, "job_id", "")
    if kind == "link_job":
        sources = list(detail.models.models)
        source = sources[0] if sources else None
    else:
        source = detail.model
    return job_id, {
        "name": source.name if source else "",
        "source_producer": source.producer_id if source else "",
        "device": "" if kind == "quantize_job" else detail.device.name,
        "target": detail.target_model.model_id
        if kind in ("compile_job", "quantize_job", "link_job")
        else "",
    }


def _job_from_sdk(client: Any, job_id: str) -> dict[str, Any]:
    """Public-API fallback for a job that the bulk list did not return."""
    job = client.get_job(job_id)
    source = getattr(job, "model", None) or (getattr(job, "models", None) or [None])[0]
    target = job.get_target_model() if hasattr(job, "get_target_model") else None
    device = getattr(job, "device", None)
    return {
        "name": source.name if source else "",
        "source_producer": getattr(source, "_producer_id", "") or "",
        "device": device.name if device else "",
        "target": target.model_id if target else "",
    }


def fetch(client: Any) -> list[dict[str, Any]]:
    """All models of the account, newest first."""
    from qai_hub import public_rest_api as api  # noqa: PLC0415 - lazy: heavy or load-order dependent

    models = _pages(client, api.get_model_list, "models")
    jobs: dict[str, dict[str, Any] | None] = {}
    try:
        # Without a creator the site returns every job of the organization,
        # which can be millions.
        me = client._api_call(api.get_auth_user).email
        for pb in _pages(client, api.get_job_list, "jobs", creator=me):
            job_id, info = _job_info(pb)
            jobs[job_id] = info
    except Exception:  # noqa: BLE001 - internal SDK call; get_job still works
        jobs = {}

    def job(job_id: str) -> dict[str, Any] | None:
        if job_id not in jobs:
            try:
                jobs[job_id] = _job_from_sdk(client, job_id)
            except Exception:  # noqa: BLE001 - shown as "unknown"
                jobs[job_id] = None
        return jobs[job_id]

    rows = []
    for pb in models:
        model = client._make_model(pb)
        row = {
            "model_id": pb.model_id,
            "name": pb.name,
            "type": type_label(model.model_type),
            "device": None,
            "origin": "uploaded",
            "intermediate": False,
            "created_at": pb.creation_time.seconds,
        }
        if pb.producer_id:
            info = job(pb.producer_id)
            if info is None:
                row["origin"] = "unknown"
            else:
                row.update(
                    origin="compiled",
                    device=info["device"] or None,
                    intermediate=info["target"] != pb.model_id,
                )
                # a source that is itself a job result leads further back
                seen = {pb.producer_id}
                while info["source_producer"] and info["source_producer"] not in seen:
                    seen.add(info["source_producer"])
                    earlier = job(info["source_producer"])
                    if earlier is None:
                        break
                    info = earlier
                row["name"] = info["name"] or pb.name
        rows.append(row)
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return rows


def normalize(text: str) -> str:
    return re.sub(r"[\s_\-]+", "_", text.strip().lower())


def query(
    rows: list[dict[str, Any]],
    *,
    q: str = "",
    model_type: str = "",
    show_intermediate: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """Filter, then page."""
    visible = [r for r in rows if show_intermediate or not r["intermediate"]]
    types = sorted({r["type"] for r in visible})
    needle = normalize(q)
    found = [
        r
        for r in visible
        if (not model_type or r["type"] == model_type)
        and (
            not needle
            or any(needle in normalize(str(r[k] or "")) for k in ("model_id", "name", "device"))
        )
    ]
    return {**paginate(found, page, page_size), "types": types}


def paginate(found: list[Any], page: int, page_size: int) -> dict[str, Any]:
    page_size = min(max(page_size, 1), 100)
    pages = max((len(found) + page_size - 1) // page_size, 1)
    page = min(max(page, 1), pages)
    return {
        "items": found[(page - 1) * page_size : page * page_size],
        "total": len(found),
        "page": page,
        "pages": pages,
    }


class ModelCache:
    """One fetched list per site and token; searching and paging only read it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, int], list[dict[str, Any]]] = {}

    def rows(self, key: tuple[str, int], load: Any, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            cached = self._rows.get(key)
        if cached is None or refresh:
            cached = load()
            with self._lock:
                self._rows[key] = cached
        return cached

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()
