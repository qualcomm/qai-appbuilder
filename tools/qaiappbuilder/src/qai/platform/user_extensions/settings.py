# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""appbuilder's own settings form over the MB ``settings_schema`` storage.

The values live where MB keeps them (:mod:`.config_values`): non-secret ones in
``<data>/config/extensions/<name>.json``, secrets in ``ext.<name>``. This module
adds what appbuilder's form needs on top of ``GET/PUT .../config``: the field
declarations (labels per locale, options, bounds) and, for a secret declared
with ``x_appbuilder.settings.<key>.reveal``, its value.

Update semantics are MB's (:func:`~.config_values.config_put`): a key with a
value is validated and stored; ``null`` clears it (a secret is deleted); a key
not sent is unchanged; an undeclared key is rejected; required fields must
end up with a value.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .config_values import ConfigValidationError, ConfigValuesLike, config_get, config_put
from .host import ScopedSecrets, _field_wire
from .manifest import ExtensionManifest

__all__ = ["SettingsValidationError", "settings_view", "update_settings"]

#: Same class: a bad field is reported the same way on both routes.
SettingsValidationError = ConfigValidationError


def settings_view(
    manifest: ExtensionManifest, values: ConfigValuesLike, secrets: ScopedSecrets
) -> list[dict[str, Any]]:
    """Every declared field and its current value (secrets: ``is_set``; ``value`` if revealed)."""
    current = config_get(manifest, values, secrets)
    out: list[dict[str, Any]] = []
    for f in manifest.settings:
        item = _field_wire(f)
        if f.type == "secret":
            item["is_set"] = bool(current["secrets_set"].get(f.key))
            if f.reveal:
                item["reveal"] = True
                item["value"] = _reveal(secrets, f.key) if item["is_set"] else ""
        else:
            item["value"] = current["values"].get(f.key)
        out.append(item)
    return out


def update_settings(
    manifest: ExtensionManifest,
    values: ConfigValuesLike,
    secrets: ScopedSecrets,
    updates: Mapping[str, Any],
) -> None:
    """Validate ``updates`` as a whole, then store them (MB semantics). ``""`` for a secret
    clears it, as ``null`` does (the form sends an emptied field as ``""``)."""
    normalised = {
        k: (
            None if v == "" and (f := manifest.setting(k)) is not None and f.type == "secret" else v
        )
        for k, v in updates.items()
    }
    config_put(manifest, values, secrets, normalised)


def _reveal(secrets: ScopedSecrets, key: str) -> str:
    try:
        return secrets.get(key) if secrets.exists(key) else ""
    except Exception:  # noqa: BLE001 - no secret store: nothing to show
        return ""
