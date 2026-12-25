# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The servers the user entered, saved to a JSON file.

Passwords and key passphrases are not in that file: they go to the extension's
secret store, and only when the user asked to have them remembered.
"""

from __future__ import annotations

import json
import logging
import socket
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

__all__ = ["ServerRecord", "ServerRepository", "resolve_address"]


@dataclass(slots=True)
class ServerRecord:
    id: str
    name: str = ""
    host: str = ""
    ssh_port: int = 22
    username: str = ""
    auth_method: str = "password"
    key_path: str = ""
    remote_port: int = 28688
    enable_sso: bool = True
    release_tag: str = ""
    install_dir: str = "~/qaiappbuilder"
    remember_password: bool = True
    # IP the host name resolved to when last saved; only used to find duplicates
    address: str = ""


def resolve_address(host: str) -> str:
    """The IP ``host`` stands for, IPv4 first; ``""`` when it does not resolve."""
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return ""
    found.sort(key=lambda item: item[0] != socket.AF_INET)
    return found[0][4][0] if found else ""


class ServerRepository:
    def __init__(self, path: Path | None = None, secrets: Any = None) -> None:
        self._path = path
        self._secrets = secrets
        self._items: dict[str, ServerRecord] = {}
        self._load()

    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        known = {f.name for f in fields(ServerRecord)}
        try:
            for data in json.loads(self._path.read_text(encoding="utf-8")):
                item = ServerRecord(**{k: v for k, v in data.items() if k in known})
                self._items[item.id] = item
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            _LOG.warning("ssh_toolkit.servers_load_failed: %s", exc)

    def _write(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        part = self._path.with_suffix(".part")
        part.write_text(json.dumps([asdict(i) for i in self._items.values()]), encoding="utf-8")
        part.replace(self._path)

    def get(self, server_id: str) -> ServerRecord | None:
        return self._items.get(server_id)

    def list_all(self) -> list[ServerRecord]:
        return list(self._items.values())

    def duplicate_of(self, record: ServerRecord) -> ServerRecord | None:
        """Another saved server on the same machine."""
        host = record.host.strip().lower()
        for other in self._items.values():
            if other.id == record.id or not host:
                continue
            if other.host.strip().lower() == host:
                return other
            if record.address and record.address == other.address:
                return other
        return None

    def save(self, record: ServerRecord, password: str = "") -> None:
        """An empty ``password`` keeps the stored one, unless the login changed."""
        old = self._items.get(record.id)
        login = (record.host, record.ssh_port, record.username, record.auth_method)
        moved = old is not None and login != (old.host, old.ssh_port, old.username, old.auth_method)
        if moved or not record.remember_password:
            self._forget(record.id)
        if password and record.remember_password and self._secrets is not None:
            self._secrets.set(record.id, password)
        self._items[record.id] = record
        self._write()

    def delete(self, server_id: str) -> None:
        self._forget(server_id)
        self._items.pop(server_id, None)
        self._write()

    def password(self, server_id: str) -> str:
        """The remembered password; ``""`` when there is none."""
        try:
            if self._secrets is None or not self._secrets.exists(server_id):
                return ""
            return self._secrets.get(server_id)
        except Exception as exc:  # noqa: BLE001 - then the user types it again
            _LOG.warning("ssh_toolkit.password_unavailable: %s", type(exc).__name__)
            return ""

    def _forget(self, server_id: str) -> None:
        try:
            if self._secrets is not None:
                self._secrets.delete(server_id)
        except Exception as exc:  # noqa: BLE001 - nothing stored / no store
            _LOG.warning("ssh_toolkit.password_delete_failed: %s", type(exc).__name__)
