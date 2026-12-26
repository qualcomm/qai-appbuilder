# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Notify-only update check: version rules, caching, failure handling and the HTTP route."""

from __future__ import annotations

import ssl
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from interfaces.http.routes import system
from qai.platform import update_check as uc

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("current", "latest", "expected"),
    [
        ("3.2.1", "v3.2.2", True),
        ("3.2.9", "3.2.10", True),  # numeric, not string, comparison
        ("3.2.2", "3.2.2", False),
        ("3.2.2", "3.2.1", False),  # withdrawn release / dev build
        ("3.3.0-beta.1", "3.3.0", True),
        ("3.3.0", "3.3.0-beta.1", False),
        ("3.3.0-beta.2", "3.3.0-beta.10", True),
        ("3.3.0-beta.1", "3.3.0-rc.1", True),
        ("3.2.1", "nightly", False),
        ("garbage", "3.2.2", False),
        (None, "3.2.2", False),
    ],
)
def test_is_newer(current, latest, expected):
    assert uc.is_newer(current, latest) is expected


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def make(fetch, *, current="3.2.1", proxy=None, clock=None):
    return uc.UpdateChecker(
        current_version=current, proxy_provider=proxy, fetch=fetch, clock=clock or Clock()
    )


def release(tag="v3.2.2", **extra):
    url = f"https://github.com/o/r/releases/tag/{tag}"
    return {"tag_name": tag, "body": " notes ", "html_url": url, **extra}


def test_newer_release_is_reported_with_notes_and_link():
    info = make(lambda p, t, c: release()).check()
    assert (info.status, info.current, info.latest) == ("available", "3.2.1", "3.2.2")
    assert info.notes == "notes"
    assert info.url == "https://github.com/o/r/releases/tag/v3.2.2"
    assert info.checked_at > 0


def test_same_older_draft_and_prerelease_are_up_to_date():
    assert make(lambda p, t, c: release("v3.2.1")).check().status == "up_to_date"
    assert make(lambda p, t, c: release("v3.0.0")).check().status == "up_to_date"
    pre = make(lambda p, t, c: release("v9.0.0", prerelease=True))
    assert pre.check().status == "up_to_date"
    draft = make(lambda p, t, c: release("v9.0.0", draft=True))
    assert draft.check().status == "up_to_date"


def test_foreign_release_link_is_replaced_by_the_releases_page():
    info = make(lambda p, t, c: release(html_url="https://evil.example/x")).check()
    assert info.url == uc.RELEASES_PAGE


def test_result_is_cached_until_forced():
    calls = []

    def fetch(p, t, c):
        calls.append(1)
        return release()

    c = make(fetch)
    c.check()
    c.check()
    assert len(calls) == 1
    c.check(force=True)
    assert len(calls) == 2


def test_cache_expires():
    clock, calls = Clock(), []

    def fetch(p, t, c):
        calls.append(1)
        return release()

    c = make(fetch, clock=clock)
    c.check()
    clock.now += uc.OK_TTL_S + 1
    c.check()
    assert len(calls) == 2


def test_failure_is_unknown_not_an_error_and_retried_soon():
    clock, calls = Clock(), []

    def fetch(p, t, c):
        calls.append(1)
        raise OSError("offline")

    c = make(fetch, clock=clock)
    assert c.check().status == "unknown"
    c.check()
    assert len(calls) == 1  # not retried on every call
    clock.now += uc.FAIL_TTL_S + 1
    c.check()
    assert len(calls) == 2


def test_a_failure_keeps_the_last_good_answer():
    clock, state = Clock(), {"ok": True}

    def fetch(p, t, c):
        if state["ok"]:
            return release()
        raise OSError("offline")

    c = make(fetch, clock=clock)
    assert c.check().status == "available"
    state["ok"] = False
    assert c.check(force=True).status == "available"


def test_dev_tree_never_goes_online():
    def fetch(p, t, c):
        raise AssertionError("must not be called")

    assert make(fetch, current="0.0.0-dev").check().status == "unknown"


def test_proxy_is_read_live_and_a_broken_provider_is_not_fatal():
    seen = []
    make(lambda p, t, c: seen.append(p) or release(), proxy=lambda: "http://proxy:8080").check()
    assert seen == ["http://proxy:8080"]

    def boom():
        raise RuntimeError("no secret store")

    assert make(lambda p, t, c: release(), proxy=boom).check().status == "unknown"


def test_route_reports_update_and_never_claims_self_update(monkeypatch, tmp_path):
    monkeypatch.setattr(system, "_app_version", lambda root: "3.2.1")
    # The default ``fetch`` is bound at definition time, so replace the checker factory instead.
    monkeypatch.setattr(
        system,
        "_build_update_checker",
        lambda container: uc.UpdateChecker(
            current_version="3.2.1", fetch=lambda p, t, c: release()
        ),
    )
    app = FastAPI()
    app.include_router(system.build_router(container=SimpleNamespace(repo_root=tmp_path)))
    r = TestClient(app).get("/api/system/update")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "available"
    assert body["latest"] == "3.2.2"
    assert body["can_self_update"] is False


# ---- channels -------------------------------------------------------------


def listing(*tags_and_flags):
    """A ``releases`` list in PUBLICATION order (newest first), like the GitHub API returns it."""
    return [release(tag, prerelease=pre) for tag, pre in tags_and_flags]


def test_beta_offers_the_highest_version_not_the_latest_published():
    # a 3.2.2 hotfix was published AFTER the 3.3.0 betas: the betas are still the higher versions
    data = listing(
        ("v3.2.2", False),
        ("v3.3.0-beta.2", True),
        ("v3.3.0-beta.10", True),
        ("v3.3.0-beta.1", True),
    )
    info = make(lambda p, t, c: data).check(channel="beta")
    assert (info.status, info.latest) == ("available", "3.3.0-beta.10")
    assert (info.prerelease, info.channel) == (True, "beta")


def test_stable_ignores_prereleases_even_when_github_does_not_flag_them():
    data = listing(("v3.3.0-beta.1", False), ("v3.2.2", False), ("v3.4.0", True))
    assert uc.pick_release(data, "stable")["tag_name"] == "v3.2.2"
    assert uc.pick_release(data, "beta")["tag_name"] == "v3.4.0"


def test_the_final_release_beats_its_betas_and_drafts_are_ignored():
    data = listing(("v3.3.0-beta.3", True), ("v3.3.0", False))
    data.append(release("v9.9.9", draft=True))
    assert uc.pick_release(data, "beta")["tag_name"] == "v3.3.0"


def test_a_beta_user_is_never_offered_a_lower_stable_version():
    data = listing(("v3.2.2", False), ("v3.3.0-beta.2", True))
    on_beta2 = make(lambda p, t, c: data, current="3.3.0-beta.2")
    assert on_beta2.check(channel="stable").status == "up_to_date"
    on_beta1 = make(lambda p, t, c: data, current="3.3.0-beta.1")
    assert on_beta1.check(channel="beta").status == "available"


def test_unknown_channel_falls_back_to_stable_and_junk_is_ignored():
    assert uc.normalize_channel("BETA ") == "beta"
    assert uc.normalize_channel("nightly") == "stable"
    assert uc.normalize_channel(None) == "stable"
    junk = [{"tag_name": "nightly"}, "x", None, {"message": "rate limited"}]
    assert uc.pick_release(junk, "beta") is None


def test_cache_is_kept_per_channel():
    calls = []

    def fetch(p, t, c):
        calls.append(c)
        return listing(("v3.3.0-beta.1", True), ("v3.2.2", False))

    chk = make(fetch)
    assert chk.check(channel="stable").latest == "3.2.2"
    assert chk.check(channel="beta").latest == "3.3.0-beta.1"
    chk.check(channel="stable")
    chk.check(channel="beta")
    assert calls == ["stable", "beta"]  # each channel fetched once, never the other's answer


def test_route_passes_the_channel_through(monkeypatch, tmp_path):
    seen = []

    def fetch(p, t, c):
        seen.append(c)
        return listing(("v3.3.0-beta.1", True))

    checker = uc.UpdateChecker(current_version="3.2.1", fetch=fetch)
    monkeypatch.setattr(system, "_build_update_checker", lambda container: checker)
    app = FastAPI()
    app.include_router(system.build_router(container=SimpleNamespace(repo_root=tmp_path)))
    body = TestClient(app).get("/api/system/update", params={"channel": "beta"}).json()
    assert (body["status"], body["latest"], body["prerelease"], body["channel"]) == (
        "available",
        "3.3.0-beta.1",
        True,
        "beta",
    )
    assert seen == ["beta"]


def test_tls_uses_the_os_store_and_still_verifies():
    ctx = uc._ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname
    assert not ctx.verify_flags & ssl.VERIFY_X509_STRICT


def test_a_failed_lookup_is_logged_without_proxy_credentials(caplog):
    def fetch(p, t, c):
        raise OSError("cannot connect via http://user:secret@proxy:8080")

    assert make(fetch).check().status == "unknown"
    assert "update check failed: OSError" in caplog.text
    assert "secret" not in caplog.text
