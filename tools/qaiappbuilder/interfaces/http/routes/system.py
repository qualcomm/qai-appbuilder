# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""System / health / build-info / edition / reboot routes.

Thin "interfaces adapter": no business logic, just exposes
process-level diagnostic data + lifecycle signal from
``apps.api.di.Container`` over HTTP.

This module owns the 4 process-level routes under ``/api/system``:
- ``GET  /api/system/health``      — liveness + DB pragma snapshot
- ``GET  /api/system/build-info``  — package metadata + edition + paths
- ``GET  /api/system/edition``     — ``{"edition": "external"|"internal"}``
- ``GET  /api/system/update``      — notify-only "is there a newer release?" (never installs)
- ``POST /api/system/reboot``      — schedule a supervisor restart (202,
  external contract: exit code 75)

The other "system / settings / config" routes that legacy inventory
``02-routes.md`` §3.10 grouped under "system" have been redistributed
to their owning bounded contexts during the S3..S6 BC carving:

- ``/api/forge-config``, ``/api/preferences``, ``/api/proxy``,
  ``/api/settings/{dep_broker,exec_broker,process_proxy,file_broker,
  project_snapshot,file_watcher}`` → ``user_prefs`` (see
  ``interfaces/http/routes/user_prefs.py``).
- ``/api/versions/*`` (download / install / status) →
  ``model_catalog`` (see ``interfaces/http/routes/model_catalog.py``).
- ``/api/code-personas/*`` → ``ai_coding`` (see
  ``interfaces/http/routes/ai_coding.py``).

The historical migration audit lives in ``PR-030-manifest.md`` §3.
"""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Query, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

if TYPE_CHECKING:  # pragma: no cover
    from apps.api.di import Container

_START_TIME = time.time()


# ---- Response DTOs --------------------------------------------------------


class HealthResponse(BaseModel):
    """``GET /api/system/health`` payload."""

    status: str
    db: dict[str, object]
    timestamp: str


class BuildInfoResponse(BaseModel):
    """``GET /api/system/build-info`` payload."""

    name: str
    version: str
    edition: str
    python_path: str
    data_dir: str


class EditionResponse(BaseModel):
    """``GET /api/system/edition`` payload."""

    edition: str
    #: Convenience boolean (``edition == "internal"``), kept for API
    #: compatibility. Non-sensitive: it only reveals which build this is.
    is_internal: bool


class UpdateInfoResponse(BaseModel):
    """``GET /api/system/update`` payload (notify only: nothing is downloaded or installed).

    ``status``: ``available`` | ``up_to_date`` | ``unknown`` (offline, rate limited, dev build).
    ``can_self_update`` is False here on purpose: this page cannot update itself; the installed
    desktop app does that in its own shell and never shows this notice.
    """

    status: str
    current: str
    latest: str | None = None
    notes: str = ""
    url: str
    checked_at: int = 0
    can_self_update: bool = False
    channel: str = "stable"
    prerelease: bool = False


class RebootResponse(BaseModel):
    """``POST /api/system/reboot`` payload.

    ``exit_code`` echoes the supervisor contract (default 75) so the
    caller can verify the server is wired correctly before triggering.
    """

    status: str
    exit_code: int


class PythonInfoResponse(BaseModel):
    version: str
    executable: str
    platform: str


class PlatformInfoResponse(BaseModel):
    system: str
    machine: str
    release: str


class UptimeResponse(BaseModel):
    start_time: str
    uptime_seconds: float


class DiskUsageResponse(BaseModel):
    total: int
    used: int
    free: int
    path: str


class ContactSupportResponse(BaseModel):
    """``POST /api/system/contact-support`` payload.

    ``opened`` is ``False`` when no mail client is available (or launching it
    failed): the UI then shows ``email`` so the user can write to it by hand.
    """

    opened: bool
    email: str


class EnvResponse(BaseModel):
    PYTHONPATH: str
    PATH: str
    COMPUTERNAME: str


class FeaturesResponse(BaseModel):
    features: list[str]


class ConfigSummaryResponse(BaseModel):
    host: str
    port: int
    docs_enabled: bool
    edition: str
    csrf_enabled: bool


class WdacStatusResponse(BaseModel):
    """``GET /api/system/wdac`` payload.

    ``enabled`` is True when this host enforces code integrity in a way that
    blocks the UNSIGNED QAIRT converter ``.pyd`` (Model Builder conversion) --
    i.e. UMCI Enforced or Smart App Control On/Eval. The frontend surfaces a
    heads-up on the chat welcome screen when True. Fail-open: any non-Windows
    host or probe error reports False.
    """

    enabled: bool
    umci: int
    sac: int


class QairtVersionsResponse(BaseModel):
    """``GET /api/system/qairt-versions`` payload."""

    active_version: str | None = None
    versions: list[str]


# ---- Router factory -------------------------------------------------------


def build_router(*, container: "Container") -> APIRouter:
    """Build a router bound to the given DI container.

    The router holds no module-level state; it is reconstructed every
    time ``apps.api.main.create_app`` is called (i.e., per FastAPI app).
    """
    router = APIRouter(prefix="/api/system", tags=["system"])
    update_checker = _build_update_checker(container)

    @router.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        h = await container.database.health_check()
        return HealthResponse(
            status="ok",
            db={
                "journal_mode": h.journal_mode,
                "foreign_keys": h.foreign_keys,
                "user_version": h.user_version,
                "size_bytes": h.size_bytes,
            },
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

    @router.get("/build-info", response_model=BuildInfoResponse)
    async def build_info() -> BuildInfoResponse:
        return BuildInfoResponse(
            name="qaimodelbuilder",
            version=_app_version(container.repo_root),
            edition=container.settings.edition,
            python_path=str(container.repo_root),
            data_dir=str(container.data_paths.root),
        )

    @router.get("/update", response_model=UpdateInfoResponse)
    async def update_info(
        force: bool = Query(default=False),
        channel: str = Query(default="stable", description="stable | beta"),
    ) -> UpdateInfoResponse:
        # One blocking HTTP request at most (cached for hours): keep it off the event loop.
        info = await asyncio.to_thread(update_checker.check, force=force, channel=channel)
        return UpdateInfoResponse(
            status=info.status,
            current=info.current,
            latest=info.latest,
            notes=info.notes,
            url=info.url,
            checked_at=info.checked_at,
            channel=info.channel,
            prerelease=info.prerelease,
        )

    @router.get("/edition", response_model=EditionResponse)
    async def edition() -> EditionResponse:
        return EditionResponse(
            edition=container.settings.edition,
            is_internal=container.settings.edition == "internal",
        )

    @router.post(
        "/reboot",
        response_model=RebootResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def reboot() -> RebootResponse:
        await container.system.reboot_signal.signal_reboot(
            reason="api.system.reboot.requested"
        )
        return RebootResponse(
            status="scheduled",
            exit_code=container.settings.server.reboot_exit_code,
        )

    @router.post(
        "/exit",
        response_model=RebootResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def exit_() -> RebootResponse:
        """Schedule a clean process exit (code 0 → supervisor does NOT respawn).

        Primary caller: the Tauri desktop shell on window-close. A GUI process
        has no console so it cannot deliver ``CTRL_BREAK_EVENT`` to the backend
        for a graceful stop (see ``desktop/src-tauri/src/lib.rs``); this HTTP
        endpoint is the reliable graceful-stop channel. The 202 is flushed
        before the (debounced) exit so the shell sees a clean ack. Same
        coalescing/flush mechanism as ``/reboot`` but exit code 0.
        """
        await container.reboot_scheduler.schedule_exit(
            reason="api.system.exit.requested"
        )
        return RebootResponse(status="scheduled", exit_code=0)

    @router.get("/python-info", response_model=PythonInfoResponse)
    async def python_info() -> PythonInfoResponse:
        return PythonInfoResponse(
            version=sys.version,
            executable=sys.executable,
            platform=sys.platform,
        )

    @router.get("/platform", response_model=PlatformInfoResponse)
    async def platform_info() -> PlatformInfoResponse:
        return PlatformInfoResponse(
            system=platform.system(),
            machine=platform.machine(),
            release=platform.release(),
        )

    @router.get("/uptime", response_model=UptimeResponse)
    async def uptime() -> UptimeResponse:
        return UptimeResponse(
            start_time=datetime.fromtimestamp(
                _START_TIME, tz=timezone.utc
            ).isoformat(),
            uptime_seconds=time.time() - _START_TIME,
        )

    @router.get("/disk-usage", response_model=DiskUsageResponse)
    async def disk_usage() -> DiskUsageResponse:
        data_path = container.data_paths.root
        usage = shutil.disk_usage(str(data_path))
        return DiskUsageResponse(
            total=usage.total,
            used=usage.used,
            free=usage.free,
            path=str(data_path),
        )

    @router.get("/env", response_model=EnvResponse)
    async def env_info() -> EnvResponse:
        return EnvResponse(
            PYTHONPATH=os.environ.get("PYTHONPATH", ""),
            PATH=os.environ.get("PATH", ""),
            COMPUTERNAME=os.environ.get("COMPUTERNAME", ""),
        )

    @router.get("/features", response_model=FeaturesResponse)
    async def features() -> FeaturesResponse:
        return FeaturesResponse(
            features=[
                "chat",
                "ai_coding",
                "app_builder",
                "channels",
                "model_builder",
                "security",
            ]
        )

    @router.get("/config/summary", response_model=ConfigSummaryResponse)
    async def config_summary() -> ConfigSummaryResponse:
        return ConfigSummaryResponse(
            host=container.settings.server.host,
            port=container.settings.server.port,
            docs_enabled=container.settings.server.docs_enabled,
            edition=container.settings.edition,
            csrf_enabled=container.settings.security.csrf_enabled,
        )

    @router.get("/wdac", response_model=WdacStatusResponse)
    async def wdac_status() -> WdacStatusResponse:
        """Report whether this host enforces code integrity that blocks the
        unsigned QAIRT converter .pyd (so the Web UI can warn that Model
        Builder conversion will not work). Cached; fail-open off-Windows."""
        from apps.api._wdac_probe import get_wdac_status

        st = get_wdac_status()
        return WdacStatusResponse(enabled=st.enabled, umci=st.umci, sac=st.sac)

    @router.get("/qairt-versions", response_model=QairtVersionsResponse)
    async def qairt_versions() -> QairtVersionsResponse:
        """List installed QAIRT SDK versions from the configured SDK parent.

        The canonical ``qairt_env.json`` path is resolved once by DI. Its
        ``qairt_root`` (current installer schema) or ``qairt_sdk_root``
        (legacy/setup schema) identifies the active version directory; sibling
        directories are scanned with the strict numeric-version rule shared by
        setup tooling. Missing or malformed config degrades to the platform
        default install root and an empty version list rather than breaking the
        chat UI.
        """
        from qai.platform.qairt_versions import (
            discover_qairt_versions,
            resolve_qairt_installation,
        )

        install_root, configured_version = resolve_qairt_installation(
            container.qairt_env_file,
            fallback_root=Path("C:/Qualcomm/AIStack/QAIRT"),
        )
        versions = discover_qairt_versions(install_root)
        active_version = (
            configured_version if configured_version in versions else None
        )
        return QairtVersionsResponse(
            active_version=active_version,
            versions=versions,
        )

    @router.post("/contact-support", response_model=ContactSupportResponse)
    async def contact_support() -> ContactSupportResponse:
        """Open the default mail client on a pre-filled message to the support address.

        Done here, not with a ``mailto:`` link in the page: the backend runs on
        the user's machine in both editions, and the desktop window refuses
        non-http(s) navigations.
        """
        from qai.platform import support  # noqa: PLC0415

        url = support.build_support_mailto(
            version=_app_version(container.repo_root),
            edition=str(container.settings.edition),
            system=platform.system(),
            machine=platform.machine(),
            release=platform.release(),
        )
        opened = await asyncio.to_thread(support.open_support_mail, url)
        return ContactSupportResponse(opened=opened, email=support.SUPPORT_EMAIL)

    @router.get("/backend-log", response_class=PlainTextResponse)
    async def backend_log(
        lines: int = Query(default=2000, ge=1, le=20000),
    ) -> PlainTextResponse:
        """Tail of ``data/logs/backend.log`` (+ ``desktop-backend.log``), credentials masked.

        For the "copy / export backend log" menu items, so a user can attach it
        to a problem report. Behind the normal session gate.
        """
        from qai.platform import support  # noqa: PLC0415

        header = (
            f"QAI Appbuilder {_app_version(container.repo_root)} ({container.settings.edition})",
            f"OS: {platform.system()} {platform.release()} ({platform.machine()})",
        )
        text = await asyncio.to_thread(
            support.backend_log_text,
            container.data_paths.root / "logs",
            lines=lines,
            header=header,
        )
        return PlainTextResponse(text, media_type="text/plain; charset=utf-8")

    return router


def _build_update_checker(container: Container):
    """Per-app checker; the proxy is read live so a proxy change applies to the next lookup."""
    from apps.api._global_proxy import build_global_proxy_provider
    from qai.platform.update_check import UpdateChecker

    return UpdateChecker(
        current_version=_app_version(container.repo_root),
        proxy_provider=build_global_proxy_provider(container),
    )


def _app_version(repo_root: Path) -> str:
    """Version this build self-reports, resolved from ``build_info.json``.

    Takes the DI-resolved ``repo_root`` (never re-detects it from ``__file__``)
    so the reported version matches the tree this app was actually built for.
    """
    from qai.platform.config import resolve_app_version

    return resolve_app_version(repo_root)
