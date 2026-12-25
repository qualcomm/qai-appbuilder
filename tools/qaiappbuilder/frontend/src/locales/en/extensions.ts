// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// i18n sub-file for Settings -> Extensions (ExtensionsPanel.vue). UTF-8.
// zh-CN / zh-TW mirror the en key structure exactly (tsc + parity test).

const extensions = {
  builtin: "Built-in",
  builtinHint: "Ships with the app: you can disable it, not uninstall it.",
  title: "Extensions",
  subtitle: "Extensions add new features to the app. Install, enable and manage them here.",
  guidePrefix: "Want to build your own? See the",
  guideLink: "Extension Development Guide",
  guideSave: "Save to…",
  guideSaved: "Guide saved.",
  empty: {
    title: "No extensions installed.",
    hint: "Add a .zip or a folder, or put one into the folder above and click Reload all.",
  },
  state: {
    loaded: "Enabled",
    failed: "Failed",
    disabled: "Disabled",
    warnings: "Has warnings",
  },
  count: {
    tools: "{n} tools",
    skills: "{n} skills",
    mcp: "{n} MCP servers",
    prompts: "Prompts",
  },
  detail: {
    tools: "Tools",
    skills: "Skills",
    mcp: "MCP servers",
    prompts: "Prompts",
    settings: "Settings",
  },
  group: {
    read: "read",
    edit: "edit",
    command: "command",
    none: "always on",
  },
  action: {
    addZip: "Add .zip…",
    addFolder: "Add folder…",
    reloadAll: "Reload all",
    details: "Details",
    less: "Less",
    settings: "Settings",
    enable: "Enable",
    disable: "Disable",
    installDeps: "Install dependencies",
    reload: "Reload",
    working: "Working…",
    uninstall: "Uninstall",
    install: "Install",
    update: "Update",
  },
  install: {
    runsFrontendCode: "This extension also runs JavaScript inside the app's own page, with your session. Only install it if you fully trust where it came from.",
    title: "Install extension",
    titleUpdate: "Update extension",
    replaces: "replaces v{v}",
    runsCode: "This extension runs Python code inside the app.",
    trust: "Nothing has run yet. Install it only if you trust where it came from.",
  },
  settings: {
    title: "Settings — {name}",
    none: "This extension has no settings.",
    secretKeep: "Stored — leave empty to keep",
    secretUnset: "Not set",
    actionDone: "Done",
    saveFirst: "Save first, then run it",
    willClear: "Will be cleared on save",
    undo: "Undo",
    clear: "Clear",
  },
  uninstall: {
    title: "Uninstall {name}?",
    message: "Its tools, skills, prompts and MCP servers are removed at once.",
    purge: "Also delete its data and saved secrets",
  },
  sandbox: {
    label: "Only inside the extension",
    hint: "Its tools, skills, prompts and MCP servers are usable only after picking it from the Extension menu. This limits what the assistant sees; it is not a security sandbox.",
  },
  toast: {
    sandboxOn: "Now only usable inside the extension",
    sandboxOff: "Now usable in every chat",
    loadFailed: "Could not load extensions: {error}",
    failed: "{name} failed to load: {error}",
    depsInstalled: "Dependencies installed",
    reloadedAll: "Extensions reloaded",
    reloaded: "{name} reloaded",
    enabled: "{name} enabled",
    disabled: "{name} disabled",
    uninstalled: "{name} uninstalled",
    installed: "{name} installed",
    settingsSaved: "Settings of {name} saved",
  },
  studio: {
    name: "Extension Studio",
    prefill: "I want an extension that ",
    editPrefill: "Change the extension {name}: ",
    restorePrefill: "Restore the previous version of the extension {name}.",
    edit: "Change with AI",
    restore: "Previous version",
    export: "Export",
  },
  mode: {
    frontendFailed: "Extension UI failed to load",
    close: "Close",
    minimize: "Minimize (keeps what you typed)",
    button: "Extension",
    exit: "Leave this extension mode",
    none: "No extension adds an entry here yet.",
    settings: "Extension settings…",
  },
};

export default extensions;
