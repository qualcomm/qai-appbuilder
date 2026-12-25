# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The Linux packages published on GitHub Releases, fetched by THIS computer.

Only releases that ship ``*-linux.tar.gz`` with a sha256 digest are offered, so
a choice in the list can always be downloaded and verified.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import ssl
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

from .errors import ReleaseError

__all__ = ["Release", "ReleaseSource"]

_API = "https://api.github.com/repos/qualcomm/qai-appbuilder/releases?per_page=30"
_DOWNLOAD_PREFIX = "https://github.com/qualcomm/qai-appbuilder/releases/download/"
_TAG = re.compile(r"v3\.[0-9]+\.[0-9]+")
_ASSET = re.compile(r"QAIAppBuilder-[A-Za-z0-9._-]+-linux\.tar\.gz")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
_ATTEMPTS = 6
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Release:
    tag: str
    published_at: str
    asset_name: str
    url: str
    size: int
    sha256: str


def _known_release(version: str, size: int, sha256: str) -> Release:
    name = f"QAIAppBuilder-{version}-qairt2.48.40-linux.tar.gz"
    return Release(f"v{version}", "", name, f"{_DOWNLOAD_PREFIX}v{version}/{name}", size, sha256)


#: Offered when GitHub's API (60 anonymous requests per hour and address, so
#: often used up behind a company gateway) has never answered on this computer.
_BUILT_IN = [
    _known_release("3.2.1", 13604318, "2714abc5cdc86941183a8fbb40effbadac23d9ddbb83a41fa849578279785fe2"),
    _known_release("3.2.0", 12788461, "1192753b1ba02bebbfe4d1e824de6fb585bc99577a84a7e0e7fb6b1505943a6d"),
]


def parse_releases(payload: Any) -> list[Release]:
    """Installable releases of one API page, newest first."""
    found: list[Release] = []
    for item in payload if isinstance(payload, list) else []:
        tag = str(item.get("tag_name") or "")
        if item.get("draft") or item.get("prerelease") or not _TAG.fullmatch(tag):
            continue
        for asset in item.get("assets") or []:
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            digest = _DIGEST.fullmatch(str(asset.get("digest") or ""))
            if _ASSET.fullmatch(name) and digest and url.startswith(_DOWNLOAD_PREFIX):
                found.append(
                    Release(
                        tag=tag,
                        published_at=str(item.get("published_at") or ""),
                        asset_name=name,
                        url=url,
                        size=int(asset.get("size") or 0),
                        sha256=digest.group(1),
                    )
                )
                break
    return found


def _system_trust() -> ssl.SSLContext:
    """Certificate and host name checks against the system store.

    Python 3.13 also rejects corporate proxy roots without a key-usage
    extension; only that strictness is turned off.
    """
    context = ssl.create_default_context()
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


class ReleaseSource:
    """Lists releases and downloads one into ``cache_dir`` (kept for the next board)."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        ssl_verify: Callable[[], bool] = lambda: True,
        proxy: Callable[[], str | None] = lambda: None,
    ) -> None:
        self._cache = cache_dir
        self._ssl_verify = ssl_verify
        self._proxy = proxy
        self._known: list[Release] = []
        self._lock = asyncio.Lock()

    def path_of(self, release: Release) -> Path:
        return self._cache / release.asset_name

    def _client(self) -> httpx.AsyncClient:
        options: dict[str, Any] = {
            "timeout": httpx.Timeout(20.0, read=60.0),
            "headers": {"User-Agent": "QAIAppBuilder-SshToolkit"},
            "follow_redirects": True,
            "verify": _system_trust() if self._ssl_verify() else False,
        }
        if proxy := self._proxy():
            options["proxy"] = proxy
        return httpx.AsyncClient(**options)

    async def list(self) -> list[Release]:
        try:
            async with self._client() as client:
                response = await client.get(_API)
                response.raise_for_status()
                releases = parse_releases(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            _LOG.warning("ssh_toolkit.release_list_failed: %s", exc)
            return self._known or self._saved() or list(_BUILT_IN)
        self._known = releases
        self._save(releases)
        return releases

    def _saved(self) -> list[Release]:
        try:
            data = json.loads((self._cache / "releases.json").read_text(encoding="utf-8"))
            return [Release(**item) for item in data]
        except (OSError, ValueError, TypeError):
            return []

    def _save(self, releases: list[Release]) -> None:
        try:
            self._cache.mkdir(parents=True, exist_ok=True)
            (self._cache / "releases.json").write_text(
                json.dumps([asdict(r) for r in releases]), encoding="utf-8"
            )
        except OSError as exc:
            _LOG.warning("ssh_toolkit.release_cache_failed: %s", exc)

    async def resolve(self, tag: str) -> Release:
        """The release of ``tag``; empty means the newest one."""
        releases = self._known if any(r.tag == tag for r in self._known) else await self.list()
        for release in releases:
            if not tag or release.tag == tag:
                return release
        raise ReleaseError(f"Release {tag or '(latest)'} has no Linux package.")

    async def download(self, release: Release) -> AsyncIterator[str]:
        """Fetch ``release`` into the cache and verify it; yields progress text.

        A broken transfer resumes where it stopped.
        """
        async with self._lock:
            target = self.path_of(release)
            if target.is_file() and await asyncio.to_thread(_sha256, target) == release.sha256:
                yield "Using the copy already downloaded (sha256 verified)."
                return
            self._cache.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            reported = -10
            for attempt in range(1, _ATTEMPTS + 1):
                have = part.stat().st_size if part.is_file() else 0
                if release.size and have >= release.size:
                    break
                try:
                    headers = {"Range": f"bytes={have}-"} if have else {}
                    async with self._client() as client:
                        async with client.stream("GET", release.url, headers=headers) as response:
                            response.raise_for_status()
                            if response.status_code != 206:
                                have = 0
                            with part.open("ab" if have else "wb") as fh:
                                async for chunk in response.aiter_bytes():
                                    fh.write(chunk)
                                    have += len(chunk)
                                    percent = int(have * 100 / release.size) if release.size else 0
                                    if percent >= reported + 10:
                                        reported = percent
                                        yield f"{percent}%"
                    break
                except (httpx.HTTPError, OSError) as exc:
                    if attempt == _ATTEMPTS:
                        raise ReleaseError(
                            f"Download failed: {type(exc).__name__}: {exc}"
                        ) from exc
                    yield f"Connection lost, retrying ({attempt}/{_ATTEMPTS - 1}) ..."
                    await asyncio.sleep(min(2**attempt, 10))
            if not part.is_file() or await asyncio.to_thread(_sha256, part) != release.sha256:
                part.unlink(missing_ok=True)
                raise ReleaseError("Downloaded package does not match its sha256; try again.")
            part.replace(target)
            yield "Downloaded and sha256 verified."
