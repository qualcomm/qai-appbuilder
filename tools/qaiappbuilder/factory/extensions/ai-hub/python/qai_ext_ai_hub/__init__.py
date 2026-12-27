# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Model Center: public model packages, and compile and profile on AI Hub cloud devices."""

from __future__ import annotations

from typing import Any

_service: Any = None


def build_services(ctx: Any) -> Any:
    global _service  # noqa: PLW0603 - one instance per process
    from .modelhub.service import Service as ModelHub  # noqa: PLC0415 - lazy
    from .service import Service  # noqa: PLC0415 - lazy: heavy or load-order dependent
    from .sites import Settings, migrate_tokens  # noqa: PLC0415 - lazy: heavy or load-order dependent

    data_dir = getattr(ctx, "data_dir", None) or ctx.data_root / "ext_data" / ctx.name
    migrate_tokens(ctx, data_dir)
    _service = Service(Settings(ctx), data_dir, ctx.logger)
    _service.hub = ModelHub(ctx, data_dir / "modelhub")
    ctx.register_router(_router, prefix=f"/api/ext/{ctx.name}")
    return _service


def _router(services: Any, ctx: Any) -> Any:
    from .routes import build_router  # noqa: PLC0415 - lazy: heavy or load-order dependent

    return build_router(services)


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    from .tools import register  # noqa: PLC0415 - lazy: heavy or load-order dependent

    return register(ctx, services)


def on_shutdown(ctx: Any) -> None:
    if _service is not None:
        _service.close()
