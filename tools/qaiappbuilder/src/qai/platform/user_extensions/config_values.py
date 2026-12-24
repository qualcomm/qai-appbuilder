# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``settings_schema`` values: storage + MB-compatible read / write.

Same layout and semantics as MB ``qai.platform.extensions.runtime_config``:

* non-secret values: ``<data>/config/extensions/<name>.json`` (one flat JSON
  object per extension; :class:`JsonConfigValues`);
* secret values: the secret store, service ``ext.<name>``, key = field ``key``.

:func:`config_get` / :func:`config_put` implement ``GET/PUT
/api/extensions/{name}/config`` exactly as MB does (``{"values",
"secrets_set"}``; a ``null`` secret deletes it, an omitted key keeps it; the
whole request is validated before the first write). :func:`resolved_values`
is what ``ctx.host_settings()`` returns: every non-secret field, with the
stored value when valid, else the declared default, else ``None``.

Stdlib only.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Protocol

from .manifest import ExtensionManifest, SettingDeclaration

__all__ = [
    "CONFIG_DIRNAME",
    "ConfigSecretsLike",
    "ConfigValidationError",
    "ConfigValuesLike",
    "JsonConfigValues",
    "config_get",
    "config_put",
    "resolved_values",
]

#: ``<data>/config/extensions``: MB's location (``JsonConfigValues``).
CONFIG_DIRNAME: Final[tuple[str, str]] = ("config", "extensions")
_OWNER_NAME: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")


class ConfigValidationError(ValueError):
    """``errors`` maps a field key to a user-facing reason."""

    def __init__(self, errors: Mapping[str, str]) -> None:
        self.errors = dict(errors)
        super().__init__("; ".join(f"config field {k}: {v}" for k, v in self.errors.items()))


class ConfigValuesLike(Protocol):
    def read(self, name: str) -> Mapping[str, Any]: ...
    def write(self, name: str, values: Mapping[str, Any]) -> None: ...
    def forget(self, name: str) -> None: ...


class ConfigSecretsLike(Protocol):
    """An extension's secret space (``ext.<name>``), keyed by field."""

    def exists(self, key: str) -> bool: ...
    def set(self, key: str, value: str) -> None: ...
    def delete(self, key: str) -> None: ...


class JsonConfigValues:
    """``<root>/<name>.json`` per extension, atomic writes (in ``<data>/config/extensions``)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, name: str) -> Path:
        if not _OWNER_NAME.fullmatch(name):
            raise ValueError("invalid config owner")
        return self.root / f"{name}.json"

    def read(self, name: str) -> Mapping[str, Any]:
        try:
            value = json.loads(self._path(name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return {}  # unreadable: treated as empty, never overwritten until the next PUT
        return value if isinstance(value, dict) else {}

    def write(self, name: str, values: Mapping[str, Any]) -> None:
        path = self._path(name)
        payload = json.dumps(dict(values), ensure_ascii=False, allow_nan=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".extension-config-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def forget(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)


def _problem(field: SettingDeclaration, value: Any) -> str | None:
    try:
        field.check(value)
    except ValueError as exc:
        return str(exc)
    if field.required and field.type in ("string", "secret", "select") and not value:
        return "is required"
    return None


def resolved_values(manifest: ExtensionManifest, stored: Mapping[str, Any]) -> dict[str, Any]:
    """Every non-secret field: valid stored value, else default, else ``None``."""
    out: dict[str, Any] = {}
    for f in manifest.settings:
        if f.type == "secret":
            continue
        value = stored.get(f.key)
        if f.key in stored and _problem(f, value) is None:
            out[f.key] = value
        else:
            out[f.key] = f.default if f.has_default else None
    return out


def config_get(
    manifest: ExtensionManifest, values: ConfigValuesLike, secrets: ConfigSecretsLike
) -> dict[str, Any]:
    """MB ``ExtensionConfigService.get``: ``{"values": {...}, "secrets_set": {...}}``."""
    stored = values.read(manifest.name)
    public: dict[str, Any] = {}
    secrets_set: dict[str, bool] = {}
    for f in manifest.settings:
        if f.type == "secret":
            secrets_set[f.key] = _exists(secrets, f.key)
            continue
        if f.key in stored:
            if _problem(f, stored[f.key]) is None:
                public[f.key] = stored[f.key]
        elif f.has_default:
            public[f.key] = f.default
    return {"values": public, "secrets_set": secrets_set}


def config_put(  # noqa: PLR0912 - one branch per field type
    manifest: ExtensionManifest,
    values: ConfigValuesLike,
    secrets: ConfigSecretsLike,
    updates: Mapping[str, Any],
) -> dict[str, Any]:
    """MB ``ExtensionConfigService.put`` (validate all, then write); returns :func:`config_get`."""
    fields = {f.key: f for f in manifest.settings}
    errors: dict[str, str] = {
        k: "is not a field of this extension" for k in updates if k not in fields
    }
    current = config_get(manifest, values, secrets)
    merged = dict(current["values"])
    secret_ops: dict[str, str | None] = {}
    for key, value in updates.items():
        f = fields.get(key)
        if f is None:
            continue
        if value is None:
            if f.type == "secret":
                secret_ops[key] = None  # explicit null deletes; omission keeps
            else:
                merged.pop(key, None)  # back to the default (appbuilder: "clear")
                if f.has_default:
                    merged[key] = f.default
            continue
        problem = _problem(f, value)
        if problem:
            errors[key] = problem
        elif f.type == "secret":
            secret_ops[key] = value
        else:
            merged[key] = value
    for key, f in fields.items():
        if not f.required or key in errors:
            continue
        if f.type == "secret":
            present = (
                bool(secret_ops[key])
                if key in secret_ops
                else current["secrets_set"].get(key, False)
            )
        else:
            present = key in merged and _problem(f, merged[key]) is None
        if not present:
            errors[key] = "is required"
    if errors:
        raise ConfigValidationError(errors)
    for key, secret in secret_ops.items():
        if secret is None:
            secrets.delete(key)
        else:
            secrets.set(key, secret)
    values.write(manifest.name, merged)
    return config_get(manifest, values, secrets)


def _exists(secrets: ConfigSecretsLike, key: str) -> bool:
    try:
        return secrets.exists(key)
    except Exception:  # noqa: BLE001 - no secret store / backend failure: not set
        return False
