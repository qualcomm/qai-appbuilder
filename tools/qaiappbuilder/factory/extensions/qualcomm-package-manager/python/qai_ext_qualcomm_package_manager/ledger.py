# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLC0415, PLR0917, PLR2004 - ported runtime: HTTP status codes and small limits read better inline; keyword-style skill signatures; lazy imports break import cycles between the skill modules
"""
ledger.py - persistent ledger of CR x build judgments
=====================================================

Purpose
-------
Persist the verdicts of search_cr_in_build per "CR x build" in a local SQLite file so that
later steps can reuse them, which avoids repeated queries and "verdict drift".

Verdict drift
-------------
Asked again two days later, Qualcomm's data may have changed and so has the answer.
The ledger records every verdict as "value + time + source", so it can be traced:
  - last time it was Fixed, today it is Not Fixed -> the change is noticed
  - there is no need to wait 1-3 minutes for an async query every time

Database location
-----------------
<extension data dir>/ledger.db (provided by the host; removed with the extension's data)

Table
-----
cr_build_judgments
  id          INTEGER PRIMARY KEY AUTOINCREMENT
  cr_id       INTEGER NOT NULL          -- CR number
  build_id    TEXT    NOT NULL          -- the full build string
  status      TEXT    NOT NULL          -- Fixed / Not Fixed / NotApplicable / Queued
  is_included INTEGER NOT NULL          -- 1 = included, 0 = not included (redundant, for easy
  queries)
  source      TEXT    NOT NULL          -- origin (e.g. "search_cr_in_build")
  job_id      TEXT                      -- the async job_id it came from (optional)
  queried_at  REAL    NOT NULL          -- when it was queried (Unix time)
  note        TEXT                      -- remark (optional)

Unique constraint: (cr_id, build_id) - only the newest row of a pair is kept (UPSERT).

No dependencies
---------------
Plain stdlib sqlite3; no third-party library.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import time
from pathlib import Path

# ------------------------------------------------------------------------------
# Constants
# ------------------------------------------------------------------------------
# The four verdict values (kept in line with cr_skills._CR_STATUS_*)
STATUS_FIXED = "Fixed"
STATUS_NOT_FIXED = "Not Fixed"
STATUS_NOT_APPLICABLE = "NotApplicable"
STATUS_QUEUED = "Queued"
STATUS_UNKNOWN = "Unknown"

# Verdict lifetime (seconds): a record older than this is "stale" and worth checking again
JUDGMENT_STALE_S = 86400 * 3  # 3 days


# ------------------------------------------------------------------------------
# Database path
# ------------------------------------------------------------------------------
def _db_path() -> Path:
    """Return the ledger database path (inside the extension data directory)."""
    from .config import config_dir

    return config_dir() / "ledger.db"


# ------------------------------------------------------------------------------
# Database setup
# ------------------------------------------------------------------------------
def _get_conn(db_path: str | Path | None = None) -> sqlite3.Connection:
    """
    Open the database connection and create the tables on first use.

    Arguments:
        db_path : optional; tests pass a temporary path; None uses the default path
    """
    path = Path(db_path) if db_path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the table if it does not exist."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cr_build_judgments (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            cr_id       INTEGER NOT NULL,
            build_id    TEXT    NOT NULL,
            status      TEXT    NOT NULL,
            is_included INTEGER NOT NULL DEFAULT 0,
            source      TEXT    NOT NULL DEFAULT 'manual',
            job_id      TEXT,
            queried_at  REAL    NOT NULL,
            note        TEXT,
            UNIQUE(cr_id, build_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_cr_build
        ON cr_build_judgments(cr_id, build_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_queried_at
        ON cr_build_judgments(queried_at)
    """)
    conn.commit()


# ------------------------------------------------------------------------------
# Writing
# ------------------------------------------------------------------------------
def upsert_judgment(
    cr_id: int,
    build_id: str,
    status: str,
    source: str = "search_cr_in_build",
    job_id: str | None = None,
    note: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """
    Insert or update one CR x build verdict.

    An existing (cr_id, build_id) pair is overwritten (UPSERT).
    This is deliberate: a fresh query is more trustworthy than an old record.

    Arguments:
        cr_id    : CR number
        build_id : the full build string (e.g. "<PRODUCT>.<VERSION>.<ST_ID>.<BUILD_NUMBER>")
        status   : Fixed / Not Fixed / NotApplicable / Queued / Unknown
        source   : origin tag (default "search_cr_in_build")
        job_id   : the async job_id it came from (optional)
        note     : remark (optional)
        db_path  : tests only; overrides the default path
    """
    is_included = 1 if status == STATUS_FIXED else 0
    with _get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO cr_build_judgments
                (cr_id, build_id, status, is_included, source, job_id, queried_at, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cr_id, build_id) DO UPDATE SET
                status      = excluded.status,
                is_included = excluded.is_included,
                source      = excluded.source,
                job_id      = excluded.job_id,
                queried_at  = excluded.queried_at,
                note        = excluded.note
        """,
            (cr_id, build_id, status, is_included, source, job_id, time.time(), note),
        )
        conn.commit()


def upsert_batch(
    results: list[dict],
    source: str = "search_cr_in_build",
    job_id: str | None = None,
    db_path: str | Path | None = None,
) -> int:
    """
    Write several verdicts at once.

    Arguments:
        results : list of {"cr_id": int, "build_id": str, "status": str, "note"?: str}
        source  : origin tag
        job_id  : the async job_id it came from (optional)
        db_path : tests only

    Returns:
        the number of rows inserted or updated
    """
    if not results:
        return 0
    now = time.time()
    rows = [
        (
            int(r["cr_id"]),
            str(r["build_id"]),
            str(r.get("status", STATUS_UNKNOWN)),
            1 if r.get("status") == STATUS_FIXED else 0,
            source,
            job_id,
            now,
            r.get("note"),
        )
        for r in results
    ]
    with _get_conn(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO cr_build_judgments
                (cr_id, build_id, status, is_included, source, job_id, queried_at, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cr_id, build_id) DO UPDATE SET
                status      = excluded.status,
                is_included = excluded.is_included,
                source      = excluded.source,
                job_id      = excluded.job_id,
                queried_at  = excluded.queried_at,
                note        = excluded.note
        """,
            rows,
        )
        conn.commit()
    return len(rows)


# ------------------------------------------------------------------------------
# Reading
# ------------------------------------------------------------------------------
def get_judgment(
    cr_id: int,
    build_id: str,
    db_path: str | Path | None = None,
) -> dict | None:
    """
    Look up one CR x build verdict.

    Returns:
        a dict (with cr_id / build_id / status / is_included /
               source / job_id / queried_at / note / is_stale)
        None when it is not found
    """
    with _get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM cr_build_judgments
            WHERE cr_id = ? AND build_id = ?
        """,
            (cr_id, build_id),
        ).fetchone()
    if not row:
        return None
    return _row_to_dict(row)


def get_judgments_for_cr(
    cr_id: int,
    db_path: str | Path | None = None,
) -> list[dict]:
    """
    The verdict history of one CR over every build.

    Returns: a list ordered by queried_at, newest first
    """
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM cr_build_judgments
            WHERE cr_id = ?
            ORDER BY queried_at DESC
        """,
            (cr_id,),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_judgments_for_build(
    build_id: str,
    db_path: str | Path | None = None,
) -> list[dict]:
    """
    Every CR verdict recorded for one build.

    Returns: a list ordered by queried_at, newest first
    """
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM cr_build_judgments
            WHERE build_id = ?
            ORDER BY queried_at DESC
        """,
            (build_id,),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def query_judgments(
    cr_ids: list[int] | None = None,
    build_id: str | None = None,
    status: str | None = None,
    stale_only: bool = False,
    db_path: str | Path | None = None,
) -> list[dict]:
    """
    Flexible query over the ledger.

    Arguments:
        cr_ids     : filter by CR list (None = no filter)
        build_id   : filter by build (None = no filter)
        status     : filter by status (None = no filter)
        stale_only : return only stale records (queried_at older than JUDGMENT_STALE_S)
    """
    # Bind the entire CR list as JSON, avoiding a variable-length SQL IN clause.
    # Preserve the existing behavior: empty lists/strings disable their filters.
    params = {
        "cr_ids": json.dumps(cr_ids) if cr_ids else None,
        "build_id": build_id or None,
        "status": status or None,
        "stale_cutoff": time.time() - JUDGMENT_STALE_S if stale_only else None,
    }
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM cr_build_judgments
            WHERE (:cr_ids IS NULL OR cr_id IN (SELECT value FROM json_each(:cr_ids)))
              AND (:build_id IS NULL OR build_id = :build_id)
              AND (:status IS NULL OR status = :status)
              AND (:stale_cutoff IS NULL OR queried_at < :stale_cutoff)
            ORDER BY queried_at DESC
            """,
            params,
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


# ------------------------------------------------------------------------------
# Deleting
# ------------------------------------------------------------------------------
def delete_judgment(
    cr_id: int,
    build_id: str,
    db_path: str | Path | None = None,
) -> bool:
    """Delete one record. Returns whether a row was actually deleted."""
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            """
            DELETE FROM cr_build_judgments
            WHERE cr_id = ? AND build_id = ?
        """,
            (cr_id, build_id),
        )
        conn.commit()
    return cur.rowcount > 0


def purge_stale(
    older_than_s: int = JUDGMENT_STALE_S,
    db_path: str | Path | None = None,
) -> int:
    """
    Delete every stale record (queried_at older than older_than_s seconds).

    Returns: the number of rows deleted
    """
    cutoff = time.time() - older_than_s
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM cr_build_judgments WHERE queried_at < ?",
            (cutoff,),
        )
        conn.commit()
    return cur.rowcount


# ------------------------------------------------------------------------------
# Summary
# ------------------------------------------------------------------------------
def summary(db_path: str | Path | None = None) -> dict:
    """
    Return the ledger summary statistics.

    Returns:
        {
          "total": int,           # number of records
          "by_status": {...},     # count per status
          "stale_count": int,     # number of stale records
          "builds": [...],        # the builds involved (de-duplicated)
        }
    """
    with _get_conn(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM cr_build_judgments").fetchone()[0]

        by_status_rows = conn.execute("""
            SELECT status, COUNT(*) as cnt
            FROM cr_build_judgments
            GROUP BY status
        """).fetchall()

        stale_count = conn.execute(
            """
            SELECT COUNT(*) FROM cr_build_judgments
            WHERE queried_at < ?
        """,
            (time.time() - JUDGMENT_STALE_S,),
        ).fetchone()[0]

        builds = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT build_id FROM cr_build_judgments ORDER BY build_id"
            ).fetchall()
        ]

    return {
        "total": total,
        "by_status": {r["status"]: r["cnt"] for r in by_status_rows},
        "stale_count": stale_count,
        "builds": builds,
    }


def format_summary(db_path: str | Path | None = None) -> str:
    """Return the ledger summary as readable text."""
    s = summary(db_path)
    lines = [
        "CR x build verdict ledger summary",
        f"  Records: {s['total']}",
        f"  Stale records (> {JUDGMENT_STALE_S // 86400} days): {s['stale_count']}",
        "  By status:",
    ]
    for status, cnt in s["by_status"].items():
        icon = {
            "Fixed": "[fixed]",
            "Not Fixed": "[not fixed]",
            "NotApplicable": "[n/a]",
            "Queued": "[queued]",
        }.get(status, "[?]")
        lines.append(f"    {icon} {status}: {cnt}")
    if s["builds"]:
        lines.append(f"  Builds involved ({len(s['builds'])}):")
        for b in s["builds"][:5]:
            lines.append(f"    - {b}")
        if len(s["builds"]) > 5:
            lines.append(f"    ... {len(s['builds'])} in total")
    return "\n".join(lines)


# ------------------------------------------------------------------------------
# Internals
# ------------------------------------------------------------------------------
def _row_to_dict(row: sqlite3.Row) -> dict:
    """Turn a sqlite3.Row into a plain dict and add the is_stale flag."""
    d = dict(row)
    d["is_stale"] = (time.time() - d["queried_at"]) > JUDGMENT_STALE_S
    d["queried_at_iso"] = _ts_to_iso(d["queried_at"])
    return d


def _ts_to_iso(ts: float) -> str:
    """Unix timestamp to a readable string (local time)."""
    return (
        datetime.datetime.fromtimestamp(ts, tz=datetime.UTC)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M:%S")
    )
