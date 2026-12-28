# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The two AI Hub sites, their API tokens and SDK clients."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import net
from .errors import HubError, from_sdk

#: site -> (API and web URL, environment variable, token file of the built-in page)
SITES: dict[str, tuple[str, str, str]] = {
    "china": (
        "https://workbench.aihub.qualcomm.cn",
        "AIHUB_CHINA_API_TOKEN",
        "aihub_config_china.json",
    ),
    "global": ("https://workbench.aihub.qualcomm.com", "AIHUB_API_TOKEN", "aihub_config.json"),
}
# used when the host does not say where its model workspace is
FALLBACK_WORKSPACE = "C:/WoS_AI"


class Settings:
    """Live view of the extension settings."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    def _value(self, key: str) -> str:
        return str((self._ctx.host_settings() or {}).get(key) or "").strip()

    def site(self, requested: str | None = None) -> str:
        site = (requested or "").strip() or self._value("default_site") or "global"
        if site not in SITES:
            raise HubError("invalid_request", f"Unknown AI Hub site: {site}")
        return site

    def download_dir(self) -> Path:
        """The configured folder, else the app's model workspace."""
        configured = self._value("download_dir")
        if configured:
            return Path(configured)
        workspace = getattr(self._ctx, "model_workspace", None)
        return self.model_workspace()

    def model_workspace(self) -> Path:
        """The folder Model Builder works in."""
        workspace = getattr(self._ctx, "model_workspace", None)
        return (workspace() if workspace else None) or Path(FALLBACK_WORKSPACE)

    def token(self, site: str) -> str:
        env = os.environ.get(SITES[site][1])
        if env:
            return env
        key = f"api_token_{site}"
        try:
            store = self._ctx.secret_store()
            return str(store.get(key) or "").strip() if store.exists(key) else ""
        except Exception:  # noqa: BLE001 - no secret store: same as "not configured"
            return ""


def migrate_tokens(ctx: Any, data_dir: Path) -> None:
    """Copy tokens saved by the built-in AI Hub Device page; the old files stay.

    Done once, so that a token deleted here does not come back after a restart.
    """
    marker = data_dir / "tokens_migrated"
    if marker.exists():
        return
    failed = False
    for site, (_url, _env, filename) in SITES.items():
        try:
            store = ctx.secret_store()
            key = f"api_token_{site}"
            path = Path(ctx.data_root) / "config" / filename
            if store.exists(key) or not path.is_file():
                continue
            token = json.loads(path.read_text(encoding="utf-8-sig")).get("api_token")
            if isinstance(token, str) and token.strip():
                store.set(key, token.strip())
        except Exception as exc:  # noqa: BLE001 - never fail loading; never log values
            ctx.logger.warning("token migration for %s failed: %s", site, type(exc).__name__)
            failed = True
    if not failed:
        data_dir.mkdir(parents=True, exist_ok=True)
        marker.touch()


@contextmanager
def hub_client(settings: Settings, site: str) -> Iterator[Any]:
    """An SDK client bound to one site; SDK errors leave as HubError."""
    token = settings.token(site)
    if not token:
        raise HubError(
            "token_missing",
            f"No API token for the {site} site. Add it under Settings in the Model Center toolbar.",
            401,
        )
    try:
        from qai_hub.client import Client, ClientConfig  # noqa: PLC0415 - lazy: heavy or load-order dependent

        url = SITES[site][0]
        with net.system_trust():
            yield Client(
                config=ClientConfig(api_url=url, web_url=url, api_token=token, verbose=False)
            )
    except HubError:
        raise
    except Exception as exc:
        raise from_sdk(exc) from exc
