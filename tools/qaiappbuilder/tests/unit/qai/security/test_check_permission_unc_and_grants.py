# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""CheckPermissionUseCase — UNC default-deny and normalised grant matching.

* A UNC network path that no policy rule / grant covers is DENIED (never
  asked), with ``matched_rule_id="builtin:unc_network_default_deny"``.
* Extended-length local paths and local devices are NOT treated as UNC.
* A policy allow rule or a grant can still allow a UNC path.
* Grants are compared on their normalised form, so a differently-spelled
  request for the same file matches; a deny grant still wins.

Requests use READ masks only: write requests go through the protected-paths
black list first, which ``realpath``-resolves the target (network I/O for a
UNC path), and that check is not what these tests are about.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import pytest

from qai.security.application.use_cases import check_permission as cp
from qai.security.application.use_cases.check_permission import (
    CheckPermissionUseCase,
)
from qai.security.domain.entities import AuditEntry, PathGrant, Policy, PolicyRule
from qai.security.domain.value_objects import (
    AceMask,
    GrantSource,
    PathPattern,
    PolicyAction,
    PolicyScope,
    Resource,
    Subject,
)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_SUBJECT = Subject(kind="user", identifier="u1")
_READ = AceMask(read=True)
_UNC_RULE = "builtin:unc_network_default_deny"


class _PolicyRepo:
    def __init__(self, policy: Policy) -> None:
        self._policy = policy

    async def load(self) -> Policy:
        return self._policy


class _GrantRepo:
    def __init__(self, grants: list[PathGrant]) -> None:
        self._grants = grants

    async def list_for_subject(self, subject: Subject) -> list[PathGrant]:
        return [g for g in self._grants if g.subject == subject]


class _AuditSink:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def append(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class _Clock:
    def now(self) -> datetime:
        return _NOW


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self) -> str:
        self._n += 1
        return f"id-{self._n}"


def _grant(path: str, *, effect: str = "allow", is_directory: bool = False) -> PathGrant:
    return PathGrant(
        grant_id=f"g-{effect}-{path}",
        subject=_SUBJECT,
        path=path,
        mask=AceMask(read=True, write=True),
        source=GrantSource.USER,
        created_at=_NOW,
        effect=effect,
        is_directory=is_directory,
    )


def _use_case(
    *,
    rules: tuple[PolicyRule, ...] = (),
    grants: list[PathGrant] | None = None,
    run_mode: str = "enforce",
) -> tuple[CheckPermissionUseCase, _AuditSink]:
    audit = _AuditSink()
    uc = CheckPermissionUseCase(
        policy_repository=_PolicyRepo(Policy(version=1, updated_at=_NOW, rules=rules)),
        grant_repository=_GrantRepo(grants or []),
        audit_sink=audit,
        clock=_Clock(),
        ids=_Ids(),
        dynamic_authorization=lambda: True,
        run_mode_provider=lambda: run_mode,
    )
    return uc, audit


async def _check(uc: CheckPermissionUseCase, path: str):
    return await uc.execute(
        subject=_SUBJECT,
        resource=Resource(kind="path", identifier=path),
        requested_mask=_READ,
    )


@pytest.fixture(autouse=True)
def _clear_grant_cache():
    cp._norm_grant.cache_clear()
    yield
    cp._norm_grant.cache_clear()


# ── UNC default-deny ─────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [r"\\srv\share\a", r"\\?\UNC\srv\share\a", "//srv/share/a"])
async def test_unc_miss_is_denied_not_asked(path: str) -> None:
    uc, audit = _use_case()
    result = await _check(uc, path)
    assert result.decision is PolicyAction.DENY
    assert result.would_ask is False
    assert result.matched_rule_id == _UNC_RULE
    assert result.audit_only_override is False
    # A hard (non-ask) deny is audited immediately with the builtin rule id.
    assert len(audit.entries) == 1
    assert audit.entries[0].rule_id == _UNC_RULE
    assert audit.entries[0].decision is PolicyAction.DENY


@pytest.mark.parametrize("path", [r"\\?\C:\t\a", r"\\.\pipe\x"])
async def test_local_extended_and_device_paths_still_ask(path: str) -> None:
    uc, _ = _use_case()
    result = await _check(uc, path)
    assert result.decision is PolicyAction.DENY
    assert result.would_ask is True
    assert result.matched_rule_id != _UNC_RULE


async def test_unc_deny_is_overridden_by_audit_only() -> None:
    uc, audit = _use_case(run_mode="audit_only")
    result = await _check(uc, r"\\srv\share\a")
    assert result.decision is PolicyAction.ALLOW
    assert result.audit_only_override is True
    # The audit row still records the real (deny) decision.
    assert audit.entries[0].decision is PolicyAction.DENY
    assert audit.entries[0].rule_id == _UNC_RULE


async def test_policy_allow_rule_allows_unc() -> None:
    rule = PolicyRule(
        rule_id="allow-share",
        scope=PolicyScope.PATH,
        pattern=PathPattern(pattern=r"\\srv\share\**"),
        action=PolicyAction.ALLOW,
    )
    uc, _ = _use_case(rules=(rule,))
    result = await _check(uc, r"\\srv\share\a")
    assert result.decision is PolicyAction.ALLOW
    assert result.matched_rule_id == "allow-share"


async def test_exact_unc_grant_allows() -> None:
    grant = _grant(r"\\srv\share\a")
    uc, _ = _use_case(grants=[grant])
    result = await _check(uc, r"\\srv\share\a")
    assert result.decision is PolicyAction.ALLOW
    assert result.matched_grant_id == grant.grant_id


async def test_unc_grant_covers_extended_unc_spelling() -> None:
    grant = _grant(r"\\srv\share\a")
    uc, _ = _use_case(grants=[grant])
    result = await _check(uc, r"\\?\UNC\srv\share\a")
    assert result.decision is PolicyAction.ALLOW
    assert result.matched_grant_id == grant.grant_id


# ── normalised grant comparison ──────────────────────────────────────────

_win_only = pytest.mark.skipif(
    sys.platform != "win32", reason="case / separator folding is Windows normcase"
)


@_win_only
async def test_grant_matches_differently_spelled_request() -> None:
    grant = _grant(r"C:\Foo\Bar.txt")
    uc, _ = _use_case(grants=[grant])
    result = await _check(uc, "c:/foo/bar.txt")
    assert result.decision is PolicyAction.ALLOW
    assert result.matched_grant_id == grant.grant_id


@_win_only
async def test_normalised_deny_grant_still_wins() -> None:
    allow = _grant("c:/foo/bar.txt")
    deny = _grant(r"C:\Foo\Bar.txt", effect="deny")
    uc, _ = _use_case(grants=[allow, deny])
    result = await _check(uc, "c:/foo/bar.txt")
    assert result.decision is PolicyAction.DENY
    assert result.matched_grant_id == deny.grant_id


@_win_only
async def test_directory_grant_covers_differently_spelled_child() -> None:
    grant = _grant(r"C:\Foo", is_directory=True)
    uc, _ = _use_case(grants=[grant])
    result = await _check(uc, "c:/FOO/sub/x.txt")
    assert result.decision is PolicyAction.ALLOW
    assert result.matched_grant_id == grant.grant_id


# ── mapped drive (Z: -> \\srv\share) simulated via _absolutise ───────────


@pytest.fixture
def _mapped_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_absolutise(path: str) -> str:
        p = path.replace("/", "\\").lower()
        if p.startswith("z:\\"):
            return "\\\\srv\\share\\" + p[3:]
        return p

    monkeypatch.setattr(cp, "_absolutise", fake_absolutise)


@pytest.mark.usefixtures("_mapped_drive")
async def test_mapped_drive_request_is_not_unc_denied() -> None:
    uc, _ = _use_case()
    result = await _check(uc, r"Z:\p\f")
    assert result.decision is PolicyAction.DENY
    assert result.would_ask is True
    assert result.matched_rule_id != _UNC_RULE


@pytest.mark.usefixtures("_mapped_drive")
async def test_mapped_drive_directory_grant_covers_unc_request() -> None:
    grant = _grant(r"Z:\p", is_directory=True)
    uc, _ = _use_case(grants=[grant])
    result = await _check(uc, r"\\srv\share\p\f")
    assert result.decision is PolicyAction.ALLOW
    assert result.matched_grant_id == grant.grant_id
