# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``search_cr`` when QSC leaves a lookup Pending forever.

Field case (VIVO, reproduced): on some builds a few CRs never leave
``searchStatus: Pending``, and one of them keeps its whole batch Pending. The
tool used to wait the full 30 minutes and then report a bare timeout, with no
verdict for the healthy CRs in the batch and no hint which CR was stuck.

Now the batch gets ``SEARCH_STALL_S``; if it is still Pending, every CR is
looked up on its own; CRs that finish get their verdict, the rest come back as
``Stuck`` with their requestId (and never reach the ledger). Polling also
survives an isolated failed poll, and a 404 names the unknown build without
leaking the backend URL QSC quotes.
"""

from __future__ import annotations

import threading

import pytest
from tests.unit.factory.test_qualcomm_package_manager_extension import (  # noqa: F401 - fixture
    call,
    pkg,
    world,
)

pytestmark = pytest.mark.unit

GOOD, BAD = 4632188, 4576540
BUILD = "Hawi_Firewheel.LA_ZE.1-0_1-0.r1-00218-STD.PROD-1"
INTERNAL_404 = (
    '{"message":"404 Not Found from POST https://stardust-prd-beanstalk-pvtlnk.'
    'qpmv3-prod.qualcomm.com/crsearch/crfixdetails/","traceId":"b5bb6ae5-0b3c-4e5e"}'
)


class _FastStop:
    """The runner's stop event with the 30 s poll interval compressed to a few ms."""

    def __init__(self, real) -> None:
        self._real = real

    def is_set(self) -> bool:
        return self._real.is_set()

    def set(self) -> None:
        self._real.set()

    def wait(self, seconds: float) -> bool:
        return self._real.wait(min(seconds, 0.01))


class _Qsc:
    """A QSC whose search never finishes for BAD (and for any batch containing it)."""

    def __init__(self, *, poll_errors: int = 0) -> None:
        self.posts: list[list[int]] = []
        self._jobs: dict[str, list[int]] = {}
        self._poll_errors = poll_errors
        self._lock = threading.Lock()

    def post(self, path, body=None, params=None, *, retry=True):
        with self._lock:
            ids = list(body["changeRequestIds"])
            self.posts.append(ids)
            rid = f"req-{len(self.posts)}"
            self._jobs[rid] = ids
            return {"requestId": rid}

    def get(self, path, params=None):
        with self._lock:
            if self._poll_errors:
                self._poll_errors -= 1
                raise RuntimeError("simulated 502")
            ids = self._jobs[path.rsplit("/", 1)[-1]]
        if BAD in ids:
            return {"searchStatus": "Pending", "data": []}
        return {
            "searchStatus": "Complete",
            "data": [{"changeRequestId": c, "crStatus": "Fixed"} for c in ids],
        }


@pytest.fixture
def qsc(world, monkeypatch):  # noqa: F811 - pytest fixture injection
    cr = pkg(world, "skills.cr_skills")
    runner = pkg(world, "async_runner")
    fake = _Qsc()
    monkeypatch.setattr(runner, "_stop", _FastStop(runner._stop))
    monkeypatch.setattr(cr, "SEARCH_STALL_S", 0.3)
    monkeypatch.setattr(cr, "get_client", lambda: fake)
    return fake


def _search(world, ids):  # noqa: F811
    return call(world, "qpm_query", intent="search_cr", params={"cr_ids": ids, "build_id": BUILD})


def _ledger(world, cid):  # noqa: F811
    return pkg(world, "ledger").get_judgment(cid, BUILD)


def test_a_stuck_batch_is_split_and_the_healthy_cr_still_gets_its_verdict(world, qsc):  # noqa: F811
    out = _search(world, [GOOD, BAD])
    assert qsc.posts == [[GOOD, BAD], [GOOD], [BAD]]
    assert f"CR {GOOD} [Fixed]" in out
    assert f"CR {BAD} [Stuck]" in out and "requestId req-3" in out
    assert "each CR was looked up on its own" in out
    assert _ledger(world, GOOD)["status"] == "Fixed"
    assert _ledger(world, BAD) is None  # a stuck lookup never becomes a verdict


def test_a_single_stuck_cr_is_reported_without_splitting(world, qsc):  # noqa: F811
    out = _search(world, [BAD])
    assert qsc.posts == [[BAD]]
    assert f"CR {BAD} [Stuck]" in out and "requestId req-1" in out
    assert _ledger(world, BAD) is None


def test_a_healthy_batch_finishes_in_one_job(world, qsc):  # noqa: F811
    out = _search(world, [GOOD, 11])
    assert qsc.posts == [[GOOD, 11]]
    assert f"CR {GOOD} [Fixed]" in out and "CR 11 [Fixed]" in out
    assert "Stuck" not in out


@pytest.mark.parametrize(("errors", "finishes"), [(2, True), (3, False)])
def test_isolated_poll_failures_do_not_fail_the_job(world, qsc, errors, finishes):  # noqa: F811
    qsc._poll_errors = errors
    out = _search(world, [GOOD])
    if finishes:
        assert f"CR {GOOD} [Fixed]" in out
    else:
        assert "failed 3 times in a row" in out and "simulated 502" in out
        assert "Stuck" not in out


def test_an_unknown_build_says_so_without_the_internal_url(world, qsc):  # noqa: F811
    qsc_client = pkg(world, "qsc_client")

    def missing(*a, **kw):
        raise qsc_client.QSCNotFoundError("not found", status_code=404, body=INTERNAL_404)

    qsc.post = missing
    out = _search(world, [GOOD])
    # A product build is tried first, then an image build; a 404 on both means QSC
    # does not know the build string.
    assert f"HTTP 404 for '{BUILD}' as ProductBuild and ImageBuild" in out
    assert "QSC does not know this build" in out
    assert "https://" not in out and "stardust" not in out
    assert "<internal endpoint>" in out and "b5bb6ae5-0b3c-4e5e" in out
