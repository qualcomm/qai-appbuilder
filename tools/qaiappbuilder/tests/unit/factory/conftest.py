# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Tests of the built-in extensions still written against the retired v1 extension API.

The extension framework now follows ModelBuilder's contract
(docs/extension-compat/x_appbuilder-mb-extension-compat.md); the built-in
extensions are migrated one by one (system-info -> skill-manager ->
package-manager -> case-manager). Until an extension is migrated its tests are
not collected. Remove the file from this list together with its migration.
"""

collect_ignore = [
    "test_system_info_extension.py",
    "test_qualcomm_skill_manager_routes.py",
    "test_qualcomm_skill_manager_packages.py",
    "test_qualcomm_package_manager_extension.py",
    "test_qpm_search_stuck_pending.py",
    "test_qualcomm_case_manager_extension.py",
]
