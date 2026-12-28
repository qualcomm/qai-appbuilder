# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The Import page recognises a downloaded AI Hub package that is not packed yet."""

from types import SimpleNamespace

import pytest

from qai.app_builder.application.use_cases.deferred_routes import ImportScanBinsUseCase


@pytest.mark.parametrize("folder", ["", "net-qnn_dlc-float", "hub/v0.70.0/net-qnn_dlc-float"])
def test_downloaded_package_is_recognised(tmp_path, folder):
    package = tmp_path / "net" / folder
    package.mkdir(parents=True)
    (package / "net.dlc").write_bytes(b"0" * (2 * 1024 * 1024))
    (package / "metadata.json").write_text("{}", encoding="utf-8")
    use_case = SimpleNamespace(_WEIGHT_SUFFIXES=ImportScanBinsUseCase._WEIGHT_SUFFIXES)

    hint = ImportScanBinsUseCase.detect_unnormalized_aihub(use_case, str(tmp_path / "net"))

    assert hint is not None
    assert hint.detected_weight.endswith("net.dlc")
