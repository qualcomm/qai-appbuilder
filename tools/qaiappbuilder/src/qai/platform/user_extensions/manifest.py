# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``extension.json`` parsing + validation (MB v2 manifest + ``x_appbuilder``).

The ModelBuilder (MB) extension manifest is the only format (design doc
``docs/extension-compat/x_appbuilder-mb-extension-compat.md`` §3). appbuilder
implements a SUBSET of it and keeps its own features in the top-level
``x_appbuilder`` object, which MB ignores. Example::

    {
        "name": "demo-ext",
        "version": "1.0.0",
        "api_version": 2,
        "description": {"en": "What it does"},
        "python_package": "qai_ext_demo_ext",
        "frontend": "frontend/index.js",
        "skills_dir": "skills",
        "skills": [{"dir": "skills/demo", "editions": ["internal", "external"]}],
        "contributes": {
            "tools": [{"name": "demo_echo", "group": "read", "result_category": "query"}],
            "settings_schema": {
                "fields": [{"key": "token", "type": "secret", "label": {"en": "Token"}}]
            },
        },
        "x_appbuilder": {"prompts": [{"when": "always", "text": "..."}]},
    }

Rules:

* Top level: MB's keys only (an unknown key is an error, as in MB). appbuilder
  v1 keys (``manifest_version``, ``entry``, top-level ``tools`` / ``settings``
  / ``routes`` / ``ui`` / ``prompts`` / ``mcp_servers`` / ``dynamic_mcp_servers``)
  are refused with a migration hint. MB keys appbuilder does not implement are
  accepted and ignored.
* Required: ``name`` (= directory name), ``version`` (strict ``x.y.z``),
  ``api_version`` (= 2), ``description`` (``{en, zh-CN?, zh-TW?}``, ``en``
  required). ``python_package`` must be ``qai_ext_<name with _>``; a user
  extension's ``frontend`` must be ``frontend/index.js``.
* ``contributes.tools[]``: MB's tool object (``name``, ``group``,
  ``result_category`` required, no extra keys, no ``__`` in the name).
* ``contributes.settings_schema.fields[]``: MB's settings field (``string`` /
  ``secret`` / ``boolean`` / ``number`` / ``select``).
* ``x_appbuilder``: strict (an unknown key is an error, so a typo never
  silently disables a feature).

Pure stdlib so the platform package stays dependency-free.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

__all__ = [
    "API_VERSION",
    "DEFAULT_SKILLS_DIR",
    "FRONTEND_ENTRY",
    "MANIFEST_FILENAME",
    "MCP_TRANSPORTS",
    "PROMPT_MAX_CHARS",
    "PROMPT_WHEN",
    "RESERVED_COMMAND_NAMES",
    "SETTING_TYPES",
    "ActionDeclaration",
    "CommandDeclaration",
    "ExtensionManifest",
    "ManifestError",
    "McpServerDeclaration",
    "PromptDeclaration",
    "SettingDeclaration",
    "SettingOption",
    "SkillDeclaration",
    "SubcommandDeclaration",
    "ToolDeclaration",
    "UiDeclaration",
    "expected_python_package",
    "load_manifest",
    "parse_manifest",
    "placeholders_in",
]

MANIFEST_FILENAME: Final[str] = "extension.json"
#: The MB manifest ``api_version`` this host implements.
API_VERSION: Final[int] = 2
DEFAULT_SKILLS_DIR: Final[str] = "skills"
#: The only front-end entry MB admits for a user extension.
FRONTEND_ENTRY: Final[str] = "frontend/index.js"

_EXT_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
#: MB's pattern without its optional trailing ``_`` (appbuilder's model-side name
#: sanitizer strips it), so a name valid here is valid on both hosts.
_TOOL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
_SNAKE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]*$")
_KEBAB_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
_VERSION_RE: Final[re.Pattern[str]] = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
)
_PY_PACKAGE_RE: Final[re.Pattern[str]] = re.compile(r"^qai_ext_[a-z0-9_]+$")
_NAME_MAX: Final[int] = 64
#: Forward-slash relative path; no ``..``, no leading ``/`` or ``.`` segment (MB ``rel_path``).
_REL_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*/?$"
)
_LOCALES: Final[frozenset[str]] = frozenset({"en", "zh-CN", "zh-TW"})

# -- MB top level ------------------------------------------------------------

#: Every top-level key of MB's ``manifest.schema.json`` (MB d12d2c16b) + ``x_appbuilder``.
_MB_TOP_KEYS: Final[frozenset[str]] = frozenset(
    {
        "agents_dir",
        "api_version",
        "auth",
        "bootstrap",
        "contributes",
        "description",
        "diagnostics",
        "display_name",
        "edition_paths",
        "editions",
        "engine",
        "exports",
        "frontend",
        "guard_tokens",
        "lifecycle",
        "name",
        "permissions",
        "platforms",
        "python_package",
        "release",
        "requires",
        "secrets",
        "skills",
        "skills_dir",
        "storage",
        "version",
        "x_appbuilder",
    }
)
_REQUIRED_TOP: Final[tuple[str, ...]] = ("name", "version", "api_version", "description")
#: appbuilder v1 keys -> where they went (refused with this hint).
_V1_KEYS: Final[Mapping[str, str]] = {
    "manifest_version": "use api_version: 2",
    "entry": "use python_package (python/qai_ext_<name>/__init__.py)",
    "tools": "move to contributes.tools",
    "settings": "move to contributes.settings_schema.fields",
    "routes": "declare a FastAPI APIRouter with ctx.register_router",
    "ui": "move to x_appbuilder.ui (label -> display_name, module -> frontend)",
    "prompts": "move to x_appbuilder.prompts",
    "mcp_servers": "move to x_appbuilder.mcp_servers",
    "dynamic_mcp_servers": "move to x_appbuilder.dynamic_mcp_servers",
}
_MB_CONTRIBUTES_KEYS: Final[frozenset[str]] = frozenset(
    {
        "cli",
        "features",
        "migrations",
        "modes",
        "package_tools",
        "settings",
        "settings_schema",
        "static",
        "tables_owned",
        "tools",
    }
)
_MB_TOOL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "advertise_local",
        "advertise_modes",
        "cli_render_kind",
        "discussion_default",
        "display_group",
        "error_prefix",
        "group",
        "host_local",
        "local_excluded",
        "mutating",
        "name",
        "narrow_advice",
        "order",
        "order_after",
        "output_kind",
        "read_only_ok",
        "requires_local_caller",
        "result_category",
        "subagent_allow_types",
        "subagent_strip",
        "subagent_takeover",
        "tier",
    }
)
_TOOL_GROUPS: Final[frozenset[str | None]] = frozenset({"read", "edit", "command", None})
_RESULT_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"read", "query", "command", "subagent", "receipt", "exempt"}
)
_TOOL_BOOL_KEYS: Final[tuple[str, ...]] = (
    "advertise_local",
    "host_local",
    "local_excluded",
    "mutating",
    "read_only_ok",
    "requires_local_caller",
    "subagent_strip",
    "subagent_takeover",
)
_TOOL_ENUMS: Final[Mapping[str, frozenset[str]]] = {
    "output_kind": frozenset({"text", "dict", "envelope", "streaming"}),
    "discussion_default": frozenset({"on", "off"}),
    "tier": frozenset({"BUILTIN", "SKILL_GATED", "SERVICE_GATED", "CORE"}),
}
_SKILL_KEYS: Final[frozenset[str]] = frozenset({"dir", "editions", "default_mode"})
_SKILL_MODES: Final[frozenset[str]] = frozenset({"off", "cloud", "local", "both"})
_EDITIONS: Final[frozenset[str]] = frozenset({"internal", "external"})
_REQUIRES_KEYS: Final[frozenset[str]] = frozenset({"extensions", "python", "python_optional"})
_LIFECYCLE_KEYS: Final[frozenset[str]] = frozenset({"shutdown_timeout_s"})
_SHUTDOWN_TIMEOUT_DEFAULT: Final[int] = 5
_SHUTDOWN_TIMEOUT_MAX: Final[int] = 30

# -- settings_schema ---------------------------------------------------------

_SETTINGS_SCHEMA_KEYS: Final[frozenset[str]] = frozenset({"fields"})
_SETTING_KEYS: Final[frozenset[str]] = frozenset(
    {"key", "type", "label", "placeholder", "required", "default", "min", "max", "options"}
)
_OPTION_KEYS: Final[frozenset[str]] = frozenset({"value", "label"})
#: MB's settings field types. ``secret`` values live in the secret store ``ext.<name>``.
SETTING_TYPES: Final[frozenset[str]] = frozenset(
    {"string", "secret", "boolean", "number", "select"}
)
_SETTING_TEXT_MAX: Final[int] = 4000

# -- x_appbuilder ------------------------------------------------------------

_X_KEYS: Final[frozenset[str]] = frozenset(
    {"prompts", "ui", "tools", "mcp_servers", "dynamic_mcp_servers", "settings"}
)
_X_TOOL_KEYS: Final[frozenset[str]] = frozenset({"opens_panel", "opens_panel_key"})
_X_SETTING_KEYS: Final[frozenset[str]] = frozenset({"reveal"})
_UI_KEYS: Final[frozenset[str]] = frozenset({"icon", "actions", "commands"})
_ACTION_KEYS: Final[frozenset[str]] = frozenset(
    {"id", "label", "description", "fields", "in_settings", "requires_saved", "command_only"}
)
_COMMAND_KEYS: Final[frozenset[str]] = frozenset({"name", "description", "action", "subcommands"})
_SUBCOMMAND_KEYS: Final[frozenset[str]] = frozenset({"name", "description"})
_SUBCOMMAND_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_MAX_SUBCOMMANDS: Final[int] = 12
#: ``/<name>`` in the chat box: lowercase letters, digits, ``_``, ``-``; starts with a letter.
_COMMAND_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
_MAX_COMMANDS: Final[int] = 8
#: The chat box's own slash commands and their short aliases (``useChatCommands``), plus the
#: channel-only ``/cc`` / ``/oc`` and ``/grant``. An extension cannot take one of these names.
RESERVED_COMMAND_NAMES: Final[frozenset[str]] = frozenset(
    {
        "help",
        "h",
        "new",
        "n",
        "clear",
        "cl",
        "reboot",
        "r",
        "stop",
        "st",
        "models",
        "ms",
        "model",
        "m",
        "compact",
        "c",
        "list",
        "l",
        "use",
        "u",
        "status",
        "s",
        "rename",
        "rn",
        "delete",
        "del",
        "cc",
        "oc",
        "grant",
    }
)
_MAX_SETTINGS_ACTIONS: Final[int] = 4
_ACTION_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ICON_MAX: Final[int] = 8
_MAX_ACTIONS: Final[int] = 8
_PANEL_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_PANEL_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_MCP_KEYS: Final[frozenset[str]] = frozenset(
    {"name", "transport", "command", "args", "env", "cwd", "url", "headers", "timeout_s"}
)
_MCP_STDIO_ONLY: Final[tuple[str, ...]] = ("command", "args", "env", "cwd")
_MCP_REMOTE_ONLY: Final[tuple[str, ...]] = ("url", "headers")
MCP_TRANSPORTS: Final[frozenset[str]] = frozenset({"stdio", "http", "sse"})
#: ``${root}`` / ``${data_dir}`` / ``${python}`` / ``${setting:KEY}`` / ``${secret:KEY}``.
_PLACEHOLDER_RE: Final[re.Pattern[str]] = re.compile(r"\$\{([^}]*)\}")
_PLAIN_PLACEHOLDERS: Final[frozenset[str]] = frozenset({"root", "data_dir", "python"})
_PROMPT_KEYS: Final[frozenset[str]] = frozenset({"text", "file", "when"})
#: ``always``: end of the system prompt on every turn. ``active``: only while the user has
#: this extension's entry selected (a context message, never the system prompt).
PROMPT_WHEN: Final[frozenset[str]] = frozenset({"always", "active"})
PROMPT_MAX_CHARS: Final[int] = 8000


class ManifestError(ValueError):
    """The manifest is missing, unreadable or invalid. The message names the field."""


def expected_python_package(name: str) -> str:
    """The ``python_package`` an extension named ``name`` must declare (MB rule)."""
    return "qai_ext_" + name.replace("-", "_")


# -- declarations --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolDeclaration:
    """One ``contributes.tools[]`` entry (+ its ``x_appbuilder.tools.<name>`` extras)."""

    name: str
    group: str | None
    result_category: str
    #: MB: absent -> ``None`` -> treated as ``True`` for extension tools.
    mutating: bool | None = None
    read_only_ok: bool = False
    #: The other MB tool keys as declared (kept for the install summary; not enforced here).
    extra: Mapping[str, Any] = field(default_factory=dict)
    #: ``x_appbuilder.tools.<name>.opens_panel``: front-end panel to open after success.
    opens_panel: str = ""
    #: A result key (e.g. ``draft_id``): the panel opens once per distinct value of it.
    opens_panel_key: str = ""


@dataclass(frozen=True, slots=True)
class SkillDeclaration:
    """One ``skills[]`` entry. The skill id is the last segment of ``dir``."""

    dir: str
    editions: tuple[str, ...]
    default_mode: str | None = None

    @property
    def skill_id(self) -> str:
        return self.dir.rstrip("/").rsplit("/", 1)[-1]


@dataclass(frozen=True, slots=True)
class SettingOption:
    value: str
    label: str
    labels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SettingDeclaration:
    """One ``settings_schema.fields[]`` entry (also used for action dialog fields)."""

    key: str
    type: str
    #: English text of ``label`` (the ``en`` entry).
    label: str
    labels: Mapping[str, str] = field(default_factory=dict)
    placeholder: str = ""
    default: Any = None
    has_default: bool = False
    required: bool = False
    options: tuple[SettingOption, ...] = ()
    min: float | None = None
    max: float | None = None
    #: ``x_appbuilder.settings.<key>.reveal`` (secret only): shown back in appbuilder's form.
    reveal: bool = False

    @property
    def option_values(self) -> tuple[str, ...]:
        return tuple(o.value for o in self.options)

    def check(self, value: Any) -> Any:
        """The value normalised, or :class:`ValueError` with a user-facing reason (MB rules)."""
        if self.type in ("string", "secret", "select"):
            if not isinstance(value, str):
                raise ValueError("must be a string")
            if len(value) > _SETTING_TEXT_MAX:
                raise ValueError(f"is longer than {_SETTING_TEXT_MAX} characters")
            if self.type == "select" and value not in self.option_values:
                raise ValueError("is not a declared option")
            return value
        if self.type == "boolean":
            if not isinstance(value, bool):
                raise ValueError("must be a boolean")
            return value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("must be a finite number")
        if self.min is not None and value < self.min:
            raise ValueError("is below the minimum")
        if self.max is not None and value > self.max:
            raise ValueError("is above the maximum")
        return value


@dataclass(frozen=True, slots=True)
class ActionDeclaration:
    """One ``x_appbuilder.ui.actions[]`` entry: a button; ``fields`` open a dialog first."""

    id: str
    label: str
    description: str = ""
    fields: tuple[SettingDeclaration, ...] = ()
    labels: Mapping[str, str] = field(default_factory=dict)
    descriptions: Mapping[str, str] = field(default_factory=dict)
    #: Also a button in the settings form (no ``fields``: it runs at once).
    in_settings: bool = False
    #: With ``in_settings``: off while the form has unsaved changes.
    requires_saved: bool = False
    #: Only a slash command runs it (no toolbar button).
    command_only: bool = False


@dataclass(frozen=True, slots=True)
class SubcommandDeclaration:
    name: str
    description: str = ""
    descriptions: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CommandDeclaration:
    """``/<name> [text]`` in the chat box runs ``action`` (text -> ``ActionCall.arg``)."""

    name: str
    action: str
    description: str = ""
    descriptions: Mapping[str, str] = field(default_factory=dict)
    subcommands: tuple[SubcommandDeclaration, ...] = ()


@dataclass(frozen=True, slots=True)
class UiDeclaration:
    """``x_appbuilder.ui``: the extension's entry in the composer's Extension menu."""

    icon: str = ""
    actions: tuple[ActionDeclaration, ...] = ()
    commands: tuple[CommandDeclaration, ...] = ()

    def action(self, action_id: str) -> ActionDeclaration | None:
        return next((a for a in self.actions if a.id == action_id), None)


@dataclass(frozen=True, slots=True)
class McpServerDeclaration:
    """One ``x_appbuilder.mcp_servers[]`` entry (string values may hold placeholders)."""

    name: str
    transport: str = "stdio"
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    timeout_s: float = 30.0


@dataclass(frozen=True, slots=True)
class PromptDeclaration:
    """One ``x_appbuilder.prompts[]`` entry: exactly one of ``text`` / ``file`` is set."""

    when: str
    text: str | None = None
    file: str | None = None


@dataclass(frozen=True, slots=True)
class ExtensionManifest:
    name: str
    version: str
    #: English text of ``description``; ``descriptions`` has every locale given.
    description: str
    root: Path
    descriptions: Mapping[str, str] = field(default_factory=dict)
    #: ``display_name`` per locale (empty: not given; the UI then shows ``name``).
    display_name: Mapping[str, str] = field(default_factory=dict)
    api_version: int = API_VERSION
    #: ``qai_ext_<name>``; ``None`` = the extension has no Python code.
    python_package: str | None = None
    #: ``frontend/index.js`` or ``None``.
    frontend: str | None = None
    requires_python: tuple[str, ...] = ()
    skills_dir: str = DEFAULT_SKILLS_DIR
    skills: tuple[SkillDeclaration, ...] = ()
    tools: tuple[ToolDeclaration, ...] = ()
    settings: tuple[SettingDeclaration, ...] = ()
    #: ``lifecycle.shutdown_timeout_s`` (MB default 5).
    shutdown_timeout_s: float = float(_SHUTDOWN_TIMEOUT_DEFAULT)
    # -- x_appbuilder --
    prompts: tuple[PromptDeclaration, ...] = ()
    ui: UiDeclaration | None = None
    mcp_servers: tuple[McpServerDeclaration, ...] = ()
    #: The code may set MCP servers at run time (``ctx.set_mcp_servers``).
    dynamic_mcp_servers: bool = False

    @property
    def tool_names(self) -> frozenset[str]:
        return frozenset(t.name for t in self.tools)

    def tool(self, name: str) -> ToolDeclaration | None:
        return next((t for t in self.tools if t.name == name), None)

    def setting(self, key: str) -> SettingDeclaration | None:
        return next((s for s in self.settings if s.key == key), None)

    @property
    def label(self) -> str:
        """English display name, else the extension name."""
        return self.display_name.get("en") or self.name

    @property
    def frontend_dir(self) -> str | None:
        """The directory served to the browser (``frontend``)."""
        return self.frontend.rsplit("/", 1)[0] if self.frontend else None

    @property
    def frontend_file(self) -> str | None:
        return self.frontend.rsplit("/", 1)[1] if self.frontend else None


# -- entry points ----------------------------------------------------------------


def load_manifest(ext_dir: Path) -> ExtensionManifest:
    """Read + validate ``<ext_dir>/extension.json``."""
    path = ext_dir / MANIFEST_FILENAME
    if not path.is_file():
        raise ManifestError(f"{MANIFEST_FILENAME} not found in {ext_dir}")
    try:
        # ``utf-8-sig`` tolerates a BOM written by Windows editors.
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{path} is not valid JSON: {exc}") from exc
    return parse_manifest(raw, root=ext_dir)


def parse_manifest(raw: Any, *, root: Path) -> ExtensionManifest:
    """Validate an already-decoded manifest object."""
    obj = _object(raw, "manifest")
    v1 = sorted(k for k in obj if k in _V1_KEYS)
    if v1:
        hints = "; ".join(f"{k}: {_V1_KEYS[k]}" for k in v1)
        raise ManifestError(
            f"appbuilder v1 manifest field(s) {', '.join(map(repr, v1))} are not supported "
            f"any more (migrate to the MB v2 format: {hints})"
        )
    _known_keys(obj, _MB_TOP_KEYS, where="")
    _require(obj, _REQUIRED_TOP, where="")
    api_version = obj["api_version"]
    if isinstance(api_version, bool) or api_version != API_VERSION:
        raise ManifestError(
            f"api_version {api_version!r} is not supported (this host implements {API_VERSION})"
        )
    name = _parse_name(obj["name"], root=root)
    version = obj["version"]
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise ManifestError(f"version {version!r} must be x.y.z (e.g. 1.0.0)")
    descriptions = _i18n(obj["description"], "description")
    display_name = _i18n(obj["display_name"], "display_name") if "display_name" in obj else {}

    package = obj.get("python_package")
    if package is not None:
        if not isinstance(package, str) or not _PY_PACKAGE_RE.match(package):
            raise ManifestError(f"python_package {package!r} must match ^qai_ext_[a-z0-9_]+$")
        if package != expected_python_package(name):
            raise ManifestError(
                f"python_package {package!r} must be {expected_python_package(name)!r}"
            )
    frontend = obj.get("frontend")
    if frontend is not None and frontend != FRONTEND_ENTRY:
        raise ManifestError(f"frontend {frontend!r} must be {FRONTEND_ENTRY!r} (MB user extension)")

    contributes = _object(obj.get("contributes", {}), "contributes")
    _known_keys(contributes, _MB_CONTRIBUTES_KEYS, where="contributes")
    x_raw = _object(obj.get("x_appbuilder", {}), "x_appbuilder")
    _known_keys(x_raw, _X_KEYS, where="x_appbuilder")

    tools = _parse_tools(
        contributes.get("tools"), _object(x_raw.get("tools", {}), "x_appbuilder.tools")
    )
    if tools and package is None:
        raise ManifestError(
            "contributes.tools requires python_package (the code that registers them)"
        )
    settings = _parse_settings_schema(
        contributes.get("settings_schema"),
        _object(x_raw.get("settings", {}), "x_appbuilder.settings"),
    )
    skills_dir = _rel_path(obj.get("skills_dir", DEFAULT_SKILLS_DIR), label="skills_dir")
    ui = _parse_ui(x_raw.get("ui"))
    if ui is not None and ui.actions and package is None:
        raise ManifestError(
            "x_appbuilder.ui.actions requires python_package (the code that handles them)"
        )
    dynamic = x_raw.get("dynamic_mcp_servers", False)
    if not isinstance(dynamic, bool):
        raise ManifestError("x_appbuilder.dynamic_mcp_servers must be true or false")
    if dynamic and package is None:
        raise ManifestError(
            "x_appbuilder.dynamic_mcp_servers requires python_package (the code that sets them)"
        )
    return ExtensionManifest(
        name=name,
        version=version,
        description=descriptions["en"],
        descriptions=descriptions,
        display_name=display_name,
        root=root,
        python_package=package,
        frontend=frontend,
        requires_python=_parse_requires(obj.get("requires")),
        skills_dir=skills_dir,
        skills=_parse_skills(obj.get("skills"), skills_dir),
        tools=tools,
        settings=settings,
        shutdown_timeout_s=_parse_lifecycle(obj.get("lifecycle")),
        prompts=_parse_prompts(x_raw.get("prompts")),
        ui=ui,
        mcp_servers=_parse_mcp_servers(x_raw.get("mcp_servers"), settings),
        dynamic_mcp_servers=dynamic,
    )


def placeholders_in(value: str) -> list[str]:
    """The placeholder bodies in ``value`` (``"${secret:k}"`` -> ``["secret:k"]``)."""
    return _PLACEHOLDER_RE.findall(value)


# -- MB sections -------------------------------------------------------------------


def _parse_name(name: Any, *, root: Path) -> str:
    if not isinstance(name, str) or len(name) > _NAME_MAX or not _EXT_NAME_RE.match(name):
        raise ManifestError(
            f"name {name!r} must match ^[a-z][a-z0-9]*(-[a-z0-9]+)*$ (max {_NAME_MAX})"
        )
    if name != root.name:
        raise ManifestError(f"name {name!r} must equal its directory name {root.name!r}")
    return name


def _parse_requires(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    obj = _object(raw, "requires")
    _known_keys(obj, _REQUIRES_KEYS, where="requires")
    python = obj.get("python", [])
    if (
        not isinstance(python, list)
        or not all(isinstance(r, str) and r.strip() for r in python)
        or len(set(python)) != len(python)
    ):
        raise ManifestError("requires.python must be an array of distinct requirement strings")
    return tuple(python)


def _parse_lifecycle(raw: Any) -> float:
    if raw is None:
        return float(_SHUTDOWN_TIMEOUT_DEFAULT)
    obj = _object(raw, "lifecycle")
    _known_keys(obj, _LIFECYCLE_KEYS, where="lifecycle")
    value = obj.get("shutdown_timeout_s", _SHUTDOWN_TIMEOUT_DEFAULT)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= _SHUTDOWN_TIMEOUT_MAX
    ):
        raise ManifestError(
            f"lifecycle.shutdown_timeout_s must be an integer 1..{_SHUTDOWN_TIMEOUT_MAX}"
        )
    return float(value)


def _parse_skills(raw: Any, skills_dir: str) -> tuple[SkillDeclaration, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("skills must be an array")
    out: list[SkillDeclaration] = []
    for index, item in enumerate(raw):
        where = f"skills[{index}]"
        entry = _object(item, where)
        _known_keys(entry, _SKILL_KEYS, where=where)
        _require(entry, ("dir", "editions"), where=where)
        sub = _rel_path(entry["dir"], label=f"{where}.dir")
        if sub == skills_dir or not sub.startswith(skills_dir + "/"):
            raise ManifestError(
                f"{where}.dir {sub!r} must be a directory inside skills_dir {skills_dir!r}"
            )
        editions = entry["editions"]
        if (
            not isinstance(editions, list)
            or not editions
            or not all(e in _EDITIONS for e in editions)
            or len(set(editions)) != len(editions)
        ):
            raise ManifestError(f"{where}.editions must be a non-empty list of internal / external")
        mode = entry.get("default_mode")
        if mode is not None and mode not in _SKILL_MODES:
            raise ManifestError(f"{where}.default_mode {mode!r} must be off, cloud, local or both")
        decl = SkillDeclaration(dir=sub, editions=tuple(editions), default_mode=mode)
        if any(s.skill_id == decl.skill_id for s in out):
            raise ManifestError(f"{where}: skill {decl.skill_id!r} is declared twice")
        out.append(decl)
    return tuple(out)


def _parse_tools(raw: Any, extras: dict[str, Any]) -> tuple[ToolDeclaration, ...]:  # noqa: PLR0912
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ManifestError("contributes.tools must be an array")
    out: list[ToolDeclaration] = []
    for index, item in enumerate(raw):
        where = f"contributes.tools[{index}]"
        entry = _object(item, where)
        _known_keys(entry, _MB_TOOL_KEYS, where=where)
        _require(entry, ("name", "group", "result_category"), where=where)
        name = entry["name"]
        if (
            not isinstance(name, str)
            or len(name) > _NAME_MAX
            or "__" in name
            or not _TOOL_NAME_RE.match(name)
        ):
            raise ManifestError(
                f"{where}.name {name!r} must be lower-case letters and digits joined by single "
                f"'_', start with a letter, not end with '_', max {_NAME_MAX}"
            )
        if any(t.name == name for t in out):
            raise ManifestError(f"{where}.name {name!r} is declared twice")
        group = entry["group"]
        if group not in _TOOL_GROUPS:
            raise ManifestError(f"{where}.group {group!r} must be one of read, edit, command, null")
        category = entry["result_category"]
        if category not in _RESULT_CATEGORIES:
            raise ManifestError(
                f"{where}.result_category {category!r} must be one of "
                f"{', '.join(sorted(_RESULT_CATEGORIES))}"
            )
        for key in _TOOL_BOOL_KEYS:
            if key in entry and not isinstance(entry[key], bool):
                raise ManifestError(f"{where}.{key} must be true or false")
        for key, allowed in _TOOL_ENUMS.items():
            if key in entry and entry[key] not in allowed:
                raise ManifestError(
                    f"{where}.{key} {entry[key]!r} must be one of {', '.join(sorted(allowed))}"
                )
        if "display_group" in entry and (
            not isinstance(entry["display_group"], str)
            or not _SNAKE_ID_RE.match(entry["display_group"])
        ):
            raise ManifestError(f"{where}.display_group must be a snake_case id")
        if "order" in entry and (
            isinstance(entry["order"], bool)
            or not isinstance(entry["order"], int)
            or entry["order"] < 0
        ):
            raise ManifestError(f"{where}.order must be a non-negative integer")
        if "advertise_modes" in entry and (
            not isinstance(entry["advertise_modes"], list)
            or not all(
                isinstance(m, str) and _KEBAB_ID_RE.match(m) for m in entry["advertise_modes"]
            )
        ):
            raise ManifestError(f"{where}.advertise_modes must be an array of kebab-case ids")
        out.append(
            ToolDeclaration(
                name=name,
                group=group,
                result_category=category,
                mutating=entry.get("mutating"),
                read_only_ok=bool(entry.get("read_only_ok", False)),
                extra={
                    k: v
                    for k, v in entry.items()
                    if k not in ("name", "group", "result_category", "mutating", "read_only_ok")
                },
            )
        )
    by_name = {t.name: t for t in out}
    for tool_name, raw_extra in extras.items():
        where = f"x_appbuilder.tools.{tool_name}"
        if tool_name not in by_name:
            raise ManifestError(f"{where}: no tool {tool_name!r} in contributes.tools")
        extra = _object(raw_extra, where)
        _known_keys(extra, _X_TOOL_KEYS, where=where)
        panel = extra.get("opens_panel", "")
        key = extra.get("opens_panel_key", "")
        if not isinstance(panel, str) or (panel and not _PANEL_ID_RE.match(panel)):
            raise ManifestError(
                f"{where}.opens_panel must be a panel id (lower-case letters, digits, _ and -)"
            )
        if not isinstance(key, str) or (key and not _PANEL_KEY_RE.match(key)):
            raise ManifestError(f"{where}.opens_panel_key must be a lower-case result key")
        if key and not panel:
            raise ManifestError(f"{where}.opens_panel_key needs opens_panel")
        by_name[tool_name] = dataclasses.replace(
            by_name[tool_name], opens_panel=panel, opens_panel_key=key
        )
    return tuple(by_name[t.name] for t in out)


def _parse_settings_schema(raw: Any, extras: dict[str, Any]) -> tuple[SettingDeclaration, ...]:
    out: list[SettingDeclaration] = []
    if raw is not None:
        obj = _object(raw, "contributes.settings_schema")
        _known_keys(obj, _SETTINGS_SCHEMA_KEYS, where="contributes.settings_schema")
        _require(obj, ("fields",), where="contributes.settings_schema")
        fields = obj["fields"]
        if not isinstance(fields, list):
            raise ManifestError("contributes.settings_schema.fields must be an array")
        for index, item in enumerate(fields):
            where = f"contributes.settings_schema.fields[{index}]"
            decl = _parse_setting(item, where=where)
            if any(s.key == decl.key for s in out):
                raise ManifestError(f"{where}.key {decl.key!r} is declared twice")
            out.append(decl)
    by_key = {s.key: s for s in out}
    for key, raw_extra in extras.items():
        where = f"x_appbuilder.settings.{key}"
        if key not in by_key:
            raise ManifestError(f"{where}: no field {key!r} in contributes.settings_schema")
        extra = _object(raw_extra, where)
        _known_keys(extra, _X_SETTING_KEYS, where=where)
        reveal = extra.get("reveal", False)
        if not isinstance(reveal, bool):
            raise ManifestError(f"{where}.reveal must be true or false")
        if reveal and by_key[key].type != "secret":
            raise ManifestError(f"{where}.reveal is only valid for a secret field")
        by_key[key] = dataclasses.replace(by_key[key], reveal=reveal)
    return tuple(by_key[s.key] for s in out)


def _parse_setting(item: Any, *, where: str) -> SettingDeclaration:  # noqa: PLR0912 - one check per key
    entry = _object(item, where)
    _known_keys(entry, _SETTING_KEYS, where=where)
    _require(entry, ("key", "type", "label"), where=where)
    key, kind = entry["key"], entry["type"]
    if not isinstance(key, str) or len(key) > _NAME_MAX or not _SNAKE_ID_RE.match(key):
        raise ManifestError(f"{where}.key {key!r} must match ^[a-z][a-z0-9_]*$")
    if kind not in SETTING_TYPES:
        raise ManifestError(
            f"{where}.type {kind!r} must be one of {', '.join(sorted(SETTING_TYPES))}"
        )
    labels = _i18n(entry["label"], f"{where}.label")
    placeholder = entry.get("placeholder", "")
    if not isinstance(placeholder, str):
        raise ManifestError(f"{where}.placeholder must be a string")
    required = entry.get("required", False)
    if not isinstance(required, bool):
        raise ManifestError(f"{where}.required must be true or false")
    options: list[SettingOption] = []
    if "options" in entry:
        raw_opts = entry["options"]
        if not isinstance(raw_opts, list):
            raise ManifestError(f"{where}.options must be an array")
        for oi, opt in enumerate(raw_opts):
            ow = f"{where}.options[{oi}]"
            o = _object(opt, ow)
            _known_keys(o, _OPTION_KEYS, where=ow)
            _require(o, ("value", "label"), where=ow)
            if not isinstance(o["value"], str):
                raise ManifestError(f"{ow}.value must be a string")
            olabels = _i18n(o["label"], f"{ow}.label")
            options.append(SettingOption(value=o["value"], label=olabels["en"], labels=olabels))
    if kind == "select":
        values = [o.value for o in options]
        if not values or len(values) != len(set(values)):
            raise ManifestError(f"{where}: a select field requires unique non-empty options")
    bounds: dict[str, float] = {}
    for b in ("min", "max"):
        if b in entry:
            v = entry[b]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ManifestError(f"{where}.{b} must be a finite number")
            bounds[b] = float(v)
    if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
        raise ManifestError(f"{where}: min exceeds max")
    decl = SettingDeclaration(
        key=key,
        type=kind,
        label=labels["en"],
        labels=labels,
        placeholder=placeholder,
        required=required,
        options=tuple(options),
        min=bounds.get("min"),
        max=bounds.get("max"),
    )
    if "default" not in entry:
        return decl
    if kind == "secret":
        raise ManifestError(f"{where}: secret fields cannot declare defaults")
    try:
        default = decl.check(entry["default"])
    except ValueError as exc:
        raise ManifestError(f"{where}.default {exc}") from None
    return dataclasses.replace(decl, default=default, has_default=True)


# -- x_appbuilder sections -----------------------------------------------------------


def _parse_ui(raw: Any) -> UiDeclaration | None:  # noqa: PLR0912 - one check per ui field
    if raw is None:
        return None
    obj = _object(raw, "x_appbuilder.ui")
    _known_keys(obj, _UI_KEYS, where="x_appbuilder.ui")
    icon = obj.get("icon", "")
    if not isinstance(icon, str) or len(icon) > _ICON_MAX:
        raise ManifestError(
            f"x_appbuilder.ui.icon must be a short string (an emoji, <= {_ICON_MAX} chars)"
        )
    raw_actions = obj.get("actions", [])
    if not isinstance(raw_actions, list):
        raise ManifestError("x_appbuilder.ui.actions must be an array")
    if len(raw_actions) > _MAX_ACTIONS:
        raise ManifestError(f"x_appbuilder.ui.actions: at most {_MAX_ACTIONS} actions")
    actions: list[ActionDeclaration] = []
    for index, item in enumerate(raw_actions):
        where = f"x_appbuilder.ui.actions[{index}]"
        entry = _object(item, where)
        _known_keys(entry, _ACTION_KEYS, where=where)
        _require(entry, ("id", "label"), where=where)
        action_id = entry["id"]
        if not isinstance(action_id, str) or not _ACTION_ID_RE.match(action_id):
            raise ManifestError(f"{where}.id {action_id!r} must match ^[a-z][a-z0-9_]{{0,63}}$")
        if any(a.id == action_id for a in actions):
            raise ManifestError(f"{where}.id {action_id!r} is declared twice")
        raw_fields = entry.get("fields", [])
        if not isinstance(raw_fields, list):
            raise ManifestError(f"{where}.fields must be an array")
        fields: list[SettingDeclaration] = []
        for fi, field_raw in enumerate(raw_fields):
            f = _parse_setting(field_raw, where=f"{where}.fields[{fi}]")
            if any(x.key == f.key for x in fields):
                raise ManifestError(f"{where}.fields[{fi}].key {f.key!r} is declared twice")
            fields.append(f)
        flags: dict[str, bool] = {}
        for flag in ("in_settings", "requires_saved", "command_only"):
            value = entry.get(flag, False)
            if not isinstance(value, bool):
                raise ManifestError(f"{where}.{flag} must be true or false")
            flags[flag] = value
        if flags["command_only"] and (flags["in_settings"] or fields):
            raise ManifestError(
                f"{where}.command_only cannot be combined with in_settings or fields"
            )
        if flags["requires_saved"] and not flags["in_settings"]:
            raise ManifestError(f"{where}.requires_saved is only valid with in_settings")
        if flags["in_settings"] and fields:
            raise ManifestError(
                f"{where}: an in_settings action cannot have fields (it runs at once)"
            )
        labels = _i18n(entry["label"], f"{where}.label")
        descriptions = (
            _i18n(entry["description"], f"{where}.description") if "description" in entry else {}
        )
        actions.append(
            ActionDeclaration(
                id=action_id,
                label=labels["en"],
                labels=labels,
                description=descriptions.get("en", ""),
                descriptions=descriptions,
                fields=tuple(fields),
                **flags,
            )
        )
    if sum(1 for a in actions if a.in_settings) > _MAX_SETTINGS_ACTIONS:
        raise ManifestError(
            f"x_appbuilder.ui.actions: at most {_MAX_SETTINGS_ACTIONS} actions can have in_settings"
        )
    return UiDeclaration(
        icon=icon,
        actions=tuple(actions),
        commands=_parse_commands(obj.get("commands", []), actions),
    )


def _parse_commands(raw: Any, actions: list[ActionDeclaration]) -> tuple[CommandDeclaration, ...]:
    if not isinstance(raw, list):
        raise ManifestError("x_appbuilder.ui.commands must be an array")
    if len(raw) > _MAX_COMMANDS:
        raise ManifestError(f"x_appbuilder.ui.commands: at most {_MAX_COMMANDS} commands")
    by_id = {a.id: a for a in actions}
    out: list[CommandDeclaration] = []
    for index, item in enumerate(raw):
        where = f"x_appbuilder.ui.commands[{index}]"
        entry = _object(item, where)
        _known_keys(entry, _COMMAND_KEYS, where=where)
        _require(entry, ("name", "description", "action"), where=where)
        name = entry["name"]
        if not isinstance(name, str) or not _COMMAND_NAME_RE.match(name):
            raise ManifestError(
                f"{where}.name {name!r} must match ^[a-z][a-z0-9_-]{{0,23}}$ (typed as /name)"
            )
        if name in RESERVED_COMMAND_NAMES:
            raise ManifestError(
                f"{where}.name {name!r} is a built-in chat command and cannot be used"
            )
        if any(c.name == name for c in out):
            raise ManifestError(f"{where}.name {name!r} is declared twice")
        action_id = entry["action"]
        target = by_id.get(action_id) if isinstance(action_id, str) else None
        if target is None:
            raise ManifestError(f"{where}.action {action_id!r} is not a declared ui.actions[].id")
        if target.in_settings:
            raise ManifestError(
                f"{where}.action {action_id!r} is a settings action; a command cannot run it"
            )
        descriptions = _i18n(entry["description"], f"{where}.description")
        out.append(
            CommandDeclaration(
                name=name,
                action=action_id,
                description=descriptions["en"],
                descriptions=descriptions,
                subcommands=_parse_subcommands(entry.get("subcommands", []), where),
            )
        )
    return tuple(out)


def _parse_subcommands(raw: Any, where: str) -> tuple[SubcommandDeclaration, ...]:
    where = f"{where}.subcommands"
    if not isinstance(raw, list):
        raise ManifestError(f"{where} must be an array")
    if len(raw) > _MAX_SUBCOMMANDS:
        raise ManifestError(f"{where}: at most {_MAX_SUBCOMMANDS} subcommands")
    out: list[SubcommandDeclaration] = []
    for index, item in enumerate(raw):
        here = f"{where}[{index}]"
        entry = _object(item, here)
        _known_keys(entry, _SUBCOMMAND_KEYS, where=here)
        _require(entry, ("name", "description"), where=here)
        name = entry["name"]
        if not isinstance(name, str) or not _SUBCOMMAND_NAME_RE.match(name):
            raise ManifestError(f"{here}.name {name!r} must match ^[a-z0-9][a-z0-9_-]{{0,23}}$")
        if any(s.name == name for s in out):
            raise ManifestError(f"{here}.name {name!r} is declared twice")
        descriptions = _i18n(entry["description"], f"{here}.description")
        out.append(
            SubcommandDeclaration(
                name=name, description=descriptions["en"], descriptions=descriptions
            )
        )
    return tuple(out)


def _parse_prompts(raw: Any) -> tuple[PromptDeclaration, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("x_appbuilder.prompts must be an array")
    out: list[PromptDeclaration] = []
    for index, item in enumerate(raw):
        where = f"x_appbuilder.prompts[{index}]"
        entry = _object(item, where)
        _known_keys(entry, _PROMPT_KEYS, where=where)
        _require(entry, ("when",), where=where)
        when = entry["when"]
        if when not in PROMPT_WHEN:
            raise ManifestError(f"{where}.when {when!r} must be 'always' or 'active'")
        has_text, has_file = "text" in entry, "file" in entry
        if has_text == has_file:
            raise ManifestError(f"{where} needs exactly one of 'text' or 'file'")
        if has_text:
            text = entry["text"]
            if not isinstance(text, str) or not text.strip():
                raise ManifestError(f"{where}.text must be a non-empty string")
            if len(text) > PROMPT_MAX_CHARS:
                raise ManifestError(f"{where}.text is longer than {PROMPT_MAX_CHARS} characters")
            out.append(PromptDeclaration(when=when, text=text))
        else:
            out.append(
                PromptDeclaration(when=when, file=_rel_path(entry["file"], label=f"{where}.file"))
            )
    return tuple(out)


def _parse_mcp_servers(
    raw: Any, settings: tuple[SettingDeclaration, ...]
) -> tuple[McpServerDeclaration, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("x_appbuilder.mcp_servers must be an array")
    kinds = {s.key: s.type for s in settings}
    out: list[McpServerDeclaration] = []
    for index, item in enumerate(raw):
        where = f"x_appbuilder.mcp_servers[{index}]"
        decl = _parse_mcp_server(item, where=where, kinds=kinds)
        if any(d.name == decl.name for d in out):
            raise ManifestError(f"{where}.name {decl.name!r} is declared twice")
        out.append(decl)
    return tuple(out)


def _parse_mcp_server(item: Any, *, where: str, kinds: Mapping[str, str]) -> McpServerDeclaration:
    entry = _object(item, where)
    _known_keys(entry, _MCP_KEYS, where=where)
    _require(entry, ("name",), where=where)
    name = entry["name"]
    if not isinstance(name, str) or len(name) > _NAME_MAX or not _EXT_NAME_RE.match(name):
        raise ManifestError(
            f"{where}.name {name!r} must match ^[a-z][a-z0-9]*(-[a-z0-9]+)*$ (max {_NAME_MAX})"
        )
    transport = entry.get("transport", "stdio")
    if transport not in MCP_TRANSPORTS:
        raise ManifestError(f"{where}.transport {transport!r} must be stdio, http or sse")
    stdio = transport == "stdio"
    required, forbidden = ("command", _MCP_REMOTE_ONLY) if stdio else ("url", _MCP_STDIO_ONLY)
    if required not in entry:
        raise ManifestError(f"{where} with transport {transport!r} needs '{required}'")
    for key in forbidden:
        if key in entry:
            raise ManifestError(f"{where}.{key} is not valid for transport {transport!r}")
    timeout = entry.get("timeout_s", 30.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ManifestError(f"{where}.timeout_s must be a positive number")
    decl = McpServerDeclaration(
        name=name,
        transport=transport,
        command=_mcp_str(entry, "command", where),
        args=tuple(_mcp_str_list(entry.get("args"), f"{where}.args")),
        env=_mcp_str_map(entry.get("env"), f"{where}.env"),
        cwd=_mcp_str(entry, "cwd", where),
        url=_mcp_str(entry, "url", where),
        headers=_mcp_str_map(entry.get("headers"), f"{where}.headers"),
        timeout_s=float(timeout),
    )
    values = [v for v in (decl.command, decl.cwd, decl.url) if v is not None]
    for value in [*values, *decl.args, *decl.env.values(), *decl.headers.values()]:
        for ph in placeholders_in(value):
            _check_placeholder(ph, where=where, kinds=kinds)
    return decl


def _check_placeholder(ph: str, *, where: str, kinds: Mapping[str, str]) -> None:
    if ph in _PLAIN_PLACEHOLDERS:
        return
    kind, _, key = ph.partition(":")
    if kind == "setting" and kinds.get(key) not in (None, "secret"):
        return
    if kind == "secret" and kinds.get(key) == "secret":
        return
    if kind in ("setting", "secret"):
        wanted = "secret" if kind == "secret" else "non-secret"
        raise ManifestError(
            f"{where}: ${{{ph}}} must name a declared {wanted} settings_schema field"
        )
    raise ManifestError(
        f"{where}: unknown placeholder ${{{ph}}} "
        "(use root, data_dir, python, setting:KEY or secret:KEY)"
    )


def _mcp_str(entry: Mapping[str, Any], key: str, where: str) -> str | None:
    if key not in entry:
        return None
    value = entry[key]
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{where}.{key} must be a non-empty string")
    return value


def _mcp_str_list(raw: Any, where: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ManifestError(f"{where} must be an array of strings")
    return list(raw)


def _mcp_str_map(raw: Any, where: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and k and isinstance(v, str) for k, v in raw.items()
    ):
        raise ManifestError(f"{where} must be an object of string values")
    return dict(raw)


# -- helpers -----------------------------------------------------------------------


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{label} must be a JSON object")
    return value


def _known_keys(obj: dict[str, Any], allowed: frozenset[str], *, where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        prefix = f"{where}: " if where else ""
        raise ManifestError(
            f"{prefix}unknown field(s) {', '.join(map(repr, unknown))}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )


def _require(obj: dict[str, Any], keys: tuple[str, ...], *, where: str) -> None:
    for key in keys:
        if key not in obj:
            prefix = f"{where} " if where else ""
            raise ManifestError(f"{prefix}missing required field {key!r}")


def _rel_path(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not _REL_PATH_RE.match(value) or ".." in value.split("/"):
        raise ManifestError(
            f"{label} {value!r} must be a relative path like 'skills' or 'prompts/a.md'"
        )
    return value.rstrip("/")


def _i18n(value: Any, label: str) -> dict[str, str]:
    """MB ``i18n_text``: ``{en, zh-CN?, zh-TW?}``, ``en`` required, non-empty strings."""
    if not isinstance(value, dict):
        raise ManifestError(f'{label} must be an object {{"en": ..., "zh-CN": ..., "zh-TW": ...}}')
    unknown = sorted(set(value) - _LOCALES)
    if unknown:
        raise ManifestError(
            f"{label}: unknown locale(s) {', '.join(map(repr, unknown))} (en, zh-CN, zh-TW)"
        )
    if "en" not in value:
        raise ManifestError(f"{label} missing required field 'en'")
    for k, v in value.items():
        if not isinstance(v, str) or not v:
            raise ManifestError(f"{label}.{k} must be a non-empty string")
    return dict(value)
