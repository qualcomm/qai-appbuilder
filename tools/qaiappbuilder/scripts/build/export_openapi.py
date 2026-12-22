# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Export the backend OpenAPI schema to ``tools/openapi/api-snapshot.json``.

The frontend ``pnpm gen:types`` script (``frontend/package.json``) generates
``frontend/src/types/api.ts`` from that snapshot. The snapshot itself is NOT
committed (``.gitignore``); ``Build.bat --full`` / ``./build.sh --full`` run
this script automatically when it is missing, then ``gen:types``. After a
backend route or DTO change, re-run this script, then ``pnpm gen:types``, and
commit the regenerated ``api.ts``.

The schema is built in-process from ``create_app(...).openapi()`` rather than
fetched from a running server, because ``/openapi.json`` is disabled when the
server binds ``0.0.0.0`` or ``server.docs_enabled`` is off. The app is built
against a throw-away data directory so the export never touches ``data/``;
the lifespan (startup tasks) is not run.

Usage (with ``PYTHONPATH=<repo>/src;<repo>``; the output path does not depend
on the working directory)::

    python -m scripts.build.export_openapi [--output PATH]
    python <repo>/scripts/build/export_openapi.py [--output PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_OUTPUT = _REPO_ROOT / "tools" / "openapi" / "api-snapshot.json"
_HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def build_schema(repo_root: Path = _REPO_ROOT) -> dict:
    """Return the OpenAPI schema dict for the app rooted at ``repo_root``."""
    from apps.api.main import create_app
    from qai.platform.config.settings import load_settings

    with tempfile.TemporaryDirectory(prefix="qai-openapi-") as tmp:
        settings = load_settings(
            repo_root=repo_root,
            overrides={"data": {"data_dir": str(Path(tmp) / "data")}},
        )
        app = create_app(settings=settings, repo_root=repo_root)
        return _sort_path_methods(_dedupe_operation_ids(app.openapi()))


def _dedupe_operation_ids(schema: dict) -> dict:
    """Make every ``operationId`` unique.

    A multi-method ``@router.api_route`` (e.g. the extension dispatcher) makes
    FastAPI emit the SAME operationId for each method, which openapi-typescript
    turns into duplicate identifiers in ``api.ts``. Suffix the HTTP method onto
    every repeated id so the generated types compile.

    FastAPI derives that shared id from ``list(route.methods)[0]`` - a set, so
    the embedded method (``..._get`` vs ``..._post``) changes between runs.
    Strip it before appending the real method so the result is deterministic
    and re-exporting does not churn the committed ``api.ts``.
    """
    seen: dict[str, int] = {}
    for ops in schema.get("paths", {}).values():
        for op in ops.values():
            if isinstance(op, dict) and "operationId" in op:
                seen[op["operationId"]] = seen.get(op["operationId"], 0) + 1
    for ops in schema.get("paths", {}).values():
        for method, op in ops.items():
            if isinstance(op, dict) and seen.get(op.get("operationId", ""), 0) > 1:
                base = op["operationId"]
                for verb in _HTTP_METHODS:
                    if base.endswith(f"_{verb}"):
                        base = base[: -len(verb) - 1]
                        break
                op["operationId"] = f"{base}_{method}"
    return schema


def _sort_path_methods(schema: dict) -> dict:
    """Order each path's operations by HTTP method (stable across runs).

    A multi-method route stores its methods in a set, so FastAPI emits them in
    hash order; paths themselves keep registration order.
    """
    order = {m: i for i, m in enumerate(_HTTP_METHODS)}
    paths = schema.get("paths", {})
    for path, ops in paths.items():
        paths[path] = dict(
            sorted(ops.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0]))
        )
    return schema



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        type=Path,
        default=_DEFAULT_OUTPUT,
        help=f"output file (default: {_DEFAULT_OUTPUT.relative_to(_REPO_ROOT)})",
    )
    args = parser.parse_args(argv)

    schema = build_schema()
    output: Path = args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    # Keep FastAPI's route order (it is deterministic for a given codebase) so
    # the generated ``api.ts`` stays in registration order.
    output.write_text(
        json.dumps(schema, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"wrote {output} ({len(schema.get('paths', {}))} paths)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
