# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The release manifest: which models there are and which packages each one has."""

from __future__ import annotations

import json
import os
import platform as platform_info
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import net
from .errors import ModelHubError

MAX_JSON_BYTES = 20 * 1024 * 1024
LATEST_TTL_S = 3600
#: older releases were not checked to have a manifest
OLDEST_LISTED = (0, 53, 0)
MAX_VERSIONS = 30
UNREADABLE = "The AI Hub manifest is not readable."
_EIGHT_CORES = 8  # the X Plus with 8 cores is a chip of its own
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def safe_name(value: Any) -> str:
    """A model id or package name that may be used as a folder name."""
    if not isinstance(value, str) or not _SAFE_NAME.match(value) or value.endswith("."):
        raise ModelHubError("invalid_request", "Invalid model or package name.")
    return value


def plain(value: Any, prefix: str) -> str:
    """``RUNTIME_QNN_DLC`` -> ``qnn_dlc``."""
    return str(value or "").removeprefix(prefix).lower()


def detect_chipset() -> str:
    """The manifest's name of this computer's chip, or "" if it is not one of them."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg  # noqa: PLC0415 - Windows only

        key = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
            processor = str(winreg.QueryValueEx(handle, "ProcessorNameString")[0])
    except OSError:
        processor = platform_info.processor()
    return chipset_of(processor, os.cpu_count() or 0)


def chipset_of(processor: str, cores: int) -> str:
    if "Snapdragon" not in processor:
        return ""
    if "X2 Elite" in processor or "X2E" in processor:
        return "qualcomm-snapdragon-x2-elite"
    if "X Plus" in processor or "X1P" in processor:
        # the 10-core X Plus is the X Elite die; the 8-core one is its own chip
        chip = "x-plus-8-core" if cores == _EIGHT_CORES else "x-elite"
        return f"qualcomm-snapdragon-{chip}"
    if "X Elite" in processor or "X1E" in processor:
        return "qualcomm-snapdragon-x-elite"
    return ""


def _check_manifest(manifest: Any) -> None:
    if not isinstance(manifest, dict) or not isinstance(manifest.get("models"), list):
        raise ModelHubError("bad_manifest", UNREADABLE, 502)
    if not _VERSION.match(str(manifest.get("version") or "")):
        raise ModelHubError("bad_manifest", "The AI Hub manifest has no version.", 502)


class Catalog:
    def __init__(self, cache_dir: Path, proxy: Callable[[], str | None]) -> None:
        self._dir = cache_dir
        self._proxy = proxy
        self._lock = threading.Lock()
        self._memory: dict[str, tuple[float, Any]] = {}

    def _json(self, url: str) -> Any:
        with net.open_url(url, self._proxy()) as response:
            raw = response.read(MAX_JSON_BYTES + 1)
        if len(raw) <= MAX_JSON_BYTES:
            try:
                return json.loads(raw)
            except ValueError:
                pass
        raise ModelHubError("bad_manifest", UNREADABLE, 502)

    def _cached(self, url: str, ttl: float, refresh: bool = False) -> Any:
        with self._lock:
            hit = self._memory.get(url)
        if hit and not refresh and time.monotonic() - hit[0] < ttl:
            return hit[1]
        value = self._json(url)
        with self._lock:
            self._memory[url] = (time.monotonic(), value)
        return value

    def release(self, wanted: str, refresh: bool = False) -> dict[str, Any]:
        """The manifest of one release ("" = latest); the last good copy if offline."""
        wanted = wanted.strip().removeprefix("v")
        if wanted and not _VERSION.match(wanted):
            raise ModelHubError("invalid_request", "The release must look like 0.70.0.")
        label = f"v{wanted}" if wanted else "latest"
        copy = self._dir / f"manifest-{label}.json"
        ttl = float("inf") if wanted else LATEST_TTL_S
        try:
            manifest = self._cached(f"{net.BASE}releases/{label}/manifest.json", ttl, refresh)
            _check_manifest(manifest)
        except ModelHubError as error:
            if error.code not in ("upstream_unavailable", "tls_failed") or not copy.is_file():
                raise
            return json.loads(copy.read_text(encoding="utf-8"))
        self._dir.mkdir(parents=True, exist_ok=True)
        temporary = copy.with_name(f".{copy.name}.tmp")
        temporary.write_text(json.dumps(manifest), encoding="utf-8")
        temporary.replace(copy)
        return manifest

    def versions(self) -> list[str]:
        """Published releases, newest first; empty if the list cannot be read."""
        try:
            data = self._cached(net.VERSIONS_URL, LATEST_TTL_S)
            found = [v for v in data["releases"] if _VERSION.match(v)]
        except (ModelHubError, KeyError, TypeError):
            return []

        def number(version: str) -> tuple[int, ...]:
            return tuple(int(part) for part in version.split("."))

        found = [v for v in found if number(v) >= OLDEST_LISTED]
        return sorted(found, key=number, reverse=True)[:MAX_VERSIONS]

    def chipsets(self, manifest: dict[str, Any]) -> dict[str, str]:
        """chipset name -> marketing name; empty if the list cannot be read."""
        try:
            data = self._cached(net.check_url(manifest.get("platform_url")), float("inf"))
            return {c["name"]: c.get("marketing_name") or c["name"] for c in data["chipsets"]}
        except (ModelHubError, KeyError, TypeError):
            return {}

    def entry(self, manifest: dict[str, Any], model_id: str) -> dict[str, Any]:
        for model in manifest["models"]:
            if model.get("id") == model_id:
                return model
        raise ModelHubError("not_found", f"No such model in this release: {model_id}", 404)

    def assets(self, manifest: dict[str, Any], model_id: str) -> list[dict[str, Any]]:
        """The downloadable packages of one model, in the manifest's order."""
        url = (self.entry(manifest, model_id).get("manifest_urls") or {}).get("release_assets")
        if not url:
            return []
        data = self._cached(net.check_url(url), float("inf"))
        rows = []
        for asset in data.get("assets") or []:
            address = net.check_url(asset.get("download_url"))
            file = safe_name(address.rsplit("/", 1)[-1])
            if not file.endswith(".zip"):
                continue  # only archives can be unpacked into a package folder
            rows.append(
                {
                    "file": file,
                    "url": address,
                    "runtime": plain(asset.get("runtime"), "RUNTIME_"),
                    "precision": plain(asset.get("precision"), "PRECISION_"),
                    "chipset": str(asset.get("chipset") or ""),
                    "qairt": str((asset.get("tool_versions") or {}).get("qairt") or ""),
                }
            )
        return rows
