# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Notify-only update check (``qai.platform.update_check``).

Used by the browser edition / a source checkout, which cannot update itself: the
page only learns that a newer release exists and where to get it. Nothing is
downloaded or installed here. (The installed desktop app has its own in-place
updater in ``desktop/src-tauri/src/updater.rs``; both read the same source, the
GitHub release, so there is no manifest file to maintain.)

* A strictly newer version is the only thing reported: equal / older / a dev
  build never produce a notice.
* Two channels: ``stable`` (full releases only, GitHub's ``releases/latest``) and ``beta`` (the
  HIGHEST version among all releases, pre-releases included). ``3.3.0-beta.10`` beats
  ``3.3.0-beta.2`` and the final ``3.3.0`` beats every ``3.3.0-beta.N``. "Highest" is by
  version, never by publication date.
* The lookup is cached (a page reload must not become a GitHub request) and a
  failed lookup is cached for a short time too, so an offline machine does not
  retry on every call.
* Never raises: a network problem is ``status="unknown"``, not an error.
"""

from __future__ import annotations

import logging
import re
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

_log = logging.getLogger(__name__)

RELEASE_REPO = "qualcomm/qai-appbuilder"
API_URL = f"https://api.github.com/repos/{RELEASE_REPO}/releases/latest"
API_LIST_URL = f"https://api.github.com/repos/{RELEASE_REPO}/releases?per_page=30"
RELEASES_PAGE = f"https://github.com/{RELEASE_REPO}/releases/latest"

#: How long a successful answer is reused / how soon a failed lookup is retried.
OK_TTL_S = 6 * 3600
FAIL_TTL_S = 15 * 60

_SEMVER = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def parse_version(text: str | None) -> tuple[int, int, int, tuple[Any, ...]] | None:
    """``v3.2.2`` / ``3.2.2-beta.1`` -> a sortable key, ``None`` when not a version.

    A pre-release sorts below its release (``3.3.0-beta.1 < 3.3.0``); numeric
    pre-release parts compare as numbers and sort below alphanumeric ones
    (SemVer 2.0 §11).
    """
    if not isinstance(text, str):
        return None
    m = _SEMVER.match(text.strip())
    if m is None:
        return None
    pre = m.group("pre")
    if pre is None:
        pre_key: tuple[Any, ...] = ((1,),)  # a release outranks any pre-release of the same x.y.z
    else:
        parts = [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")]
        pre_key = ((0,), *parts)
    return int(m.group("major")), int(m.group("minor")), int(m.group("patch")), pre_key


def normalize_channel(channel: str | None) -> str:
    """Anything that is not ``beta`` is ``stable`` (junk never opts a user into pre-releases)."""
    return "beta" if isinstance(channel, str) and channel.strip().lower() == "beta" else "stable"


def pick_release(data: Any, channel: str) -> dict[str, Any] | None:
    """The release to compare against: ``latest`` (stable) or the ``releases`` list (beta).

    Drafts and tags that are not versions are ignored; on ``stable`` a pre-release (GitHub-flagged
    or by a ``-beta.N`` tag) is ignored too. Of what is left the highest version wins.
    """
    items = data if isinstance(data, list) else [data]
    best: dict[str, Any] | None = None
    best_key = None
    for r in items:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        tag = r.get("tag_name")
        key = parse_version(tag if isinstance(tag, str) else None)
        if key is None:
            continue
        is_pre = bool(r.get("prerelease")) or key[3][0] == (0,)
        if channel != "beta" and is_pre:
            continue
        if best_key is None or key > best_key:
            best, best_key = r, key
    return best


def is_newer(current: str | None, latest: str | None) -> bool:
    """Only a strictly newer ``latest`` counts; an unparsable side means "no"."""
    a, b = parse_version(current), parse_version(latest)
    if a is None or b is None:
        return False
    return b > a


@dataclass(frozen=True)
class UpdateInfo:
    """What ``GET /api/system/update`` reports."""

    #: ``up_to_date`` | ``available`` | ``unknown`` (offline, rate limited, dev build ...)
    status: str
    current: str
    latest: str | None = None
    notes: str = ""
    url: str = RELEASES_PAGE
    #: Unix seconds of the lookup this answer is based on (0 = never succeeded).
    checked_at: int = 0
    channel: str = "stable"
    #: ``latest`` is a pre-release (shown as "beta" in the UI).
    prerelease: bool = False


def _ssl_context() -> ssl.SSLContext:
    """The OS certificate store, chain and host name verified.

    A TLS-inspecting company proxy signs with a root that only the OS store knows (httpx's own
    bundle does not), and such roots often lack the key usage extension that the strict mode of
    Python 3.13 insists on; only that strictness is switched off.
    """
    context = ssl.create_default_context()
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def _fetch_latest(proxy: str | None, timeout: float, channel: str = "stable") -> Any:
    r = httpx.get(
        API_LIST_URL if channel == "beta" else API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "QAIAppBuilder-update-check",
        },
        timeout=timeout,
        follow_redirects=True,
        proxy=proxy or None,
        verify=_ssl_context(),
    )
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict | list):
        raise TypeError("unexpected release payload")
    return data


class UpdateChecker:
    """Cached, thread-safe, never-raising release lookup."""

    def __init__(
        self,
        *,
        current_version: str,
        proxy_provider: Callable[[], str | None] | None = None,
        fetch: Callable[[str | None, float, str], Any] = _fetch_latest,
        clock: Callable[[], float] = time.time,
        timeout: float = 8.0,
    ) -> None:
        self._current = current_version
        self._proxy = proxy_provider
        self._fetch = fetch
        self._clock = clock
        self._timeout = timeout
        self._lock = threading.Lock()
        # one cache entry per channel: switching channels must not show the other channel's answer
        self._cached: dict[str, UpdateInfo] = {}
        self._expires: dict[str, float] = {}

    @property
    def current(self) -> str:
        return self._current

    def check(self, *, force: bool = False, channel: str = "stable") -> UpdateInfo:
        """Blocking (one HTTP request at most); call it from a worker thread."""
        channel = normalize_channel(channel)
        with self._lock:
            now = self._clock()
            cached = self._cached.get(channel)
            if not force and cached is not None and now < self._expires.get(channel, 0.0):
                return cached
            info, ok = self._lookup(now, channel)
            self._cached[channel] = info
            self._expires[channel] = now + (OK_TTL_S if ok else FAIL_TTL_S)
            return info

    def _lookup(self, now: float, channel: str) -> tuple[UpdateInfo, bool]:
        # A dev tree reports a sentinel version: nothing meaningful to compare, so do not go online.
        if parse_version(self._current) is None or self._current.startswith("0.0.0"):
            return UpdateInfo(status="unknown", current=self._current, channel=channel), True
        try:
            proxy = self._proxy() if self._proxy else None
            data = self._fetch(proxy, self._timeout, channel)
        except Exception as exc:  # noqa: BLE001 - offline / rate limited / bad payload: "unknown"
            # the type and message only: a proxy URL with credentials must not reach the log
            reason = re.sub(r"//[^/@\s]*@", "//***@", str(exc))[:300]
            _log.warning("update check failed: %s: %s", type(exc).__name__, reason)
            previous = self._cached.get(channel)
            if previous is not None and previous.checked_at:
                return previous, False  # keep the last good answer, do not flip to "unknown"
            return UpdateInfo(status="unknown", current=self._current, channel=channel), False
        release = pick_release(data, channel)
        raw_tag = release.get("tag_name") if release else None
        tag = raw_tag if isinstance(raw_tag, str) else None
        if release is None or not is_newer(self._current, tag):
            return (
                UpdateInfo(
                    status="up_to_date",
                    current=self._current,
                    latest=tag,
                    checked_at=int(now),
                    channel=channel,
                ),
                True,
            )
        url = release.get("html_url")
        # only ever link to github.com: the value comes from a network response
        is_github = isinstance(url, str) and url.startswith("https://github.com/")
        safe_url = url if is_github else RELEASES_PAGE
        return (
            UpdateInfo(
                status="available",
                current=self._current,
                latest=str(tag).lstrip("vV"),
                notes=str(release.get("body") or "").strip()[:2000],
                url=safe_url,
                checked_at=int(now),
                channel=channel,
                prerelease=bool(release.get("prerelease")) or "-" in str(tag),
            ),
            True,
        )
