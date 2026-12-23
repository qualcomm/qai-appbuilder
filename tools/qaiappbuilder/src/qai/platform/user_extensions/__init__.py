# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""User extensions: appbuilder's MB-compatible extension host.

Loads extensions from ``<data>/extensions/<name>/`` (and the built-in
``factory/extensions``) using ModelBuilder's manifest + backend contract plus
the ``x_appbuilder`` manifest object. Design:
``docs/extension-compat/x_appbuilder-mb-extension-compat.md``.
"""

from .config_values import (
    ConfigValidationError,
    JsonConfigValues,
    config_get,
    config_put,
    resolved_values,
)
from .host import (
    CONFIG_FILENAME,
    DATA_DIRNAME,
    HOST_NAME,
    ActionCall,
    ActionResult,
    ActionValidationError,
    BuiltinExtensionError,
    ExtensionContext,
    ExtensionError,
    ExtensionPhase,
    ExtensionPhaseError,
    ExtensionSkillRoot,
    ExtensionStatus,
    PromptFragment,
    RegisteredTool,
    ResolvedMcpServer,
    RouterHost,
    ScopedSecrets,
    SecretStoreLike,
    ToolSink,
    UnknownExtensionError,
    UnsupportedMemberError,
    UserExtensionHost,
    call_handler,
    discover_extension_dirs,
    run_action,
)
from .installer import ExtensionInstaller, InstallError, StagedExtension
from .manifest import (
    API_VERSION,
    DEFAULT_SKILLS_DIR,
    FRONTEND_ENTRY,
    MANIFEST_FILENAME,
    PROMPT_MAX_CHARS,
    PROMPT_WHEN,
    RESERVED_COMMAND_NAMES,
    CommandDeclaration,
    ExtensionManifest,
    ManifestError,
    PromptDeclaration,
    SettingDeclaration,
    SkillDeclaration,
    ToolDeclaration,
    expected_python_package,
    load_manifest,
    parse_manifest,
)
from .package_check import PackageError, check_frontend_graph, check_package, check_python_package
from .settings import SettingsValidationError, settings_view, update_settings
from .state import STATE_FILENAME, ExtensionStateStore

__all__ = [
    "API_VERSION",
    "CONFIG_FILENAME",
    "DATA_DIRNAME",
    "DEFAULT_SKILLS_DIR",
    "FRONTEND_ENTRY",
    "HOST_NAME",
    "MANIFEST_FILENAME",
    "PROMPT_MAX_CHARS",
    "PROMPT_WHEN",
    "RESERVED_COMMAND_NAMES",
    "STATE_FILENAME",
    "ActionCall",
    "ActionResult",
    "ActionValidationError",
    "BuiltinExtensionError",
    "CommandDeclaration",
    "ConfigValidationError",
    "ExtensionContext",
    "ExtensionError",
    "ExtensionInstaller",
    "ExtensionManifest",
    "ExtensionPhase",
    "ExtensionPhaseError",
    "ExtensionSkillRoot",
    "ExtensionStateStore",
    "ExtensionStatus",
    "InstallError",
    "JsonConfigValues",
    "ManifestError",
    "PackageError",
    "PromptDeclaration",
    "PromptFragment",
    "RegisteredTool",
    "ResolvedMcpServer",
    "RouterHost",
    "ScopedSecrets",
    "SecretStoreLike",
    "SettingDeclaration",
    "SettingsValidationError",
    "SkillDeclaration",
    "StagedExtension",
    "ToolDeclaration",
    "ToolSink",
    "UnknownExtensionError",
    "UnsupportedMemberError",
    "UserExtensionHost",
    "call_handler",
    "check_frontend_graph",
    "check_package",
    "check_python_package",
    "config_get",
    "config_put",
    "discover_extension_dirs",
    "expected_python_package",
    "load_manifest",
    "parse_manifest",
    "resolved_values",
    "run_action",
    "settings_view",
    "update_settings",
]
